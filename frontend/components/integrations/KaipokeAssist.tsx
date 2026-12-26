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
  type AssistFrame,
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

const isTyping = (input: AssistInput) => input.type === 'text' || input.type === 'key';

interface Problem {
  title: string;
  next: string;
  retry: boolean;
}

/** 始める前の知らせと、通らなかったときに出す。 */
export const LIMIT_HINT =
  '続けて 3 回通らないと、30 分ほど始められなくなります（途中でやめたとき・時間切れも数えます）。';
/** やめる前に一度確かめる文。 */
const CANCEL_HINT = 'やめると 1 回に数えます。3 回続くと 30 分ほど始められません。';
/** 写しがこの間届かなければ、理由を出す (ミリ秒)。 */
const FRAME_LATE_MS = 5_000;
/** 自分の確認が終わった後、RPA の片づけにかかる長さの目安 (ミリ秒)。 */
const CLEANING_MS = 60_000;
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

/** サーバーの理由。文の終わりの「。」は、続けて書けるように外す。 */
const reasonOf = (e: unknown, fallback: string) =>
  (e instanceof ApiError ? apiErrorMessage(e, fallback) : fallback).replace(/。$/, '');

/** 渡せなかった操作の知らせ。押し直しを勧めるのは、画面が変わって渡さなかったと分かるときだけ。 */
function refusalText(e: unknown): string {
  const status = e instanceof ApiError ? e.status : 0;
  if (status === 400 || status === 422) return `${reasonOf(e, '操作を渡せませんでした')}。`;
  if (status !== 409) return '今の操作が届いたか分かりません。写しを見て確かめてください。';
  const reason = reasonOf(e, '操作を渡せませんでした');
  return reason.startsWith('画面が変わりました')
    ? `${reason}。`
    : `${reason.split('。')[0]}。操作が届いていることもあるので、写しを見て確かめてください。`;
}

function errorProblem(e: unknown, title: string, started = false): Problem {
  const status = e instanceof ApiError ? e.status : 0;
  const message = e instanceof ApiError ? apiErrorMessage(e, title) : title;
  if (status === 409) {
    return {
      title: message,
      next: '前に始めた確認が残っていることもあります。5 分ほど待ってからお試しください。',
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
    // 始める前の 404 は「使えない」。途中の 404 は確認が終わっただけなので、始め直せる。
    retry: started || status !== 404,
  };
}

export function KaipokeAssistButton({
  busy,
  onOpenChange,
}: {
  /** ほかの人が確認中 (始めても断られる)。 */
  busy: boolean;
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
  /** やめるかを確かめている。 */
  const [confirming, setConfirming] = useState(false);
  /** 自分の確認を終えたばかりなら 1 以上。まだ「確認中」と返るのは、自分の分の片づけ。 */
  const [cleaning, setCleaning] = useState(0);
  /** いま続いている確認。窓を閉じたとき・ページを離れるときに「やめる」を送る相手。 */
  const activeId = useRef<string | null>(null);
  /** 始める返事を待つ間に窓を閉じたか、始め直したかを見分ける番号。 */
  const attempt = useRef(0);

  useEffect(() => onOpenChange(open), [open, onOpenChange]);
  useEffect(() => {
    if (cleaning === 0) return;
    const timer = window.setTimeout(() => setCleaning(0), CLEANING_MS);
    return () => window.clearTimeout(timer);
  }, [cleaning]);

  // 終わった後の片づけに少しかかるので、3 秒後にもう一度読む (「確認中」を残さない)。
  const refreshLive = useCallback(() => {
    const read = () => void qc.invalidateQueries({ queryKey: ['integrations', 'live'] });
    read();
    window.setTimeout(read, 3_000);
  }, [qc]);
  const succeed = useCallback(() => {
    toast.success('つながりました。取り込みと送信を使えます');
    refreshLive();
  }, [refreshLive]);

  const sendCancel = useCallback(
    (id: string) => {
      setCleaning((n) => n + 1);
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
    setConfirming(false);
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
    setConfirming(false);
    setAssistId(null);
    setProblem(null);
    refreshLive();
  };
  /** ×・［やめる］。確認が続いている間は、1 回に数えることを先に伝える。 */
  const askClose = () => (problem ? close() : setConfirming(true));

  const onEnd = useCallback(
    (got: AssistRead | { error: unknown }) => {
      activeId.current = null;
      setCleaning((n) => n + 1);
      setAssistId(null);
      if ('error' in got) {
        setProblem(errorProblem(got.error, '確認を続けられませんでした', true));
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
        disabled={busy}
        onClick={() => void begin()}
        data-testid="kaipoke-assist-open"
      >
        確認を通してつなぐ
      </Button>
      {busy && (
        <span className="text-sm">
          {cleaning > 0
            ? '片づけています。少しお待ちください。'
            : 'ほかの人が確認中です。終わるまでお待ちください。'}
        </span>
      )}
      <Dialog open={open} onOpenChange={(next) => !next && askClose()}>
        {/* 中だけをスクロールさせ、［やめる］の帯が写しに重ならないようにする。 */}
        <DialogContent
          className="flex max-w-4xl flex-col overflow-hidden focus:outline-none"
          onInteractOutside={(e) => e.preventDefault()}
          onEscapeKeyDown={(e) => !problem && e.preventDefault()}
          onOpenAutoFocus={(e) => {
            // 始めの印を［やめる］に置かない (Enter でやめてしまわないように)。
            e.preventDefault();
            (e.currentTarget as HTMLElement).focus();
          }}
        >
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
            <div className="-mx-1 min-h-0 flex-1 space-y-3 overflow-y-auto px-1 pb-1">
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
            </div>
          )}
          <DialogFooter className="sm:items-center">
            {!problem && confirming ? (
              <>
                <p role="alert" className="text-sm text-warning-strong sm:mr-auto">
                  {CANCEL_HINT}
                </p>
                {/* 二度押しでやめてしまわないよう、［やめる］のあった右端には［確認を続ける］を置く。 */}
                <Button variant="outline" onClick={close} data-testid="kaipoke-assist-cancel">
                  やめる
                </Button>
                <Button key="continue" autoFocus onClick={() => setConfirming(false)}>
                  確認を続ける
                </Button>
              </>
            ) : (
              <>
                {problem?.retry && (
                  <Button onClick={() => void begin()} data-testid="kaipoke-assist-retry">
                    もう一度つなぐ
                  </Button>
                )}
                <Button variant="outline" onClick={askClose}>
                  {problem ? '閉じる' : 'やめる'}
                </Button>
              </>
            )}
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

  /** 写しが届かないときの理由。届いたら null。 */
  const [late, setLate] = useState<string | null>(null);
  const lateReason = useRef('');
  const arrivedAt = useRef(0);

  // ── 操作の待ちと、押した後の受け止め (下の send を参照)。
  const [refused, setRefused] = useState<{ text: string; dropped: boolean } | null>(null);
  /** 断られた後、新しい写しが出るまでに打った文字も渡さない (値の意味は hold と同じ)。 */
  const refusing = useRef<number | null>(null);
  const [pressed, setPressed] = useState<FramePoint | null>(null);
  const pending = useRef<AssistInput[]>([]);
  /** 押した後、新しい写しが出るまで次を受けない。値より後に頼んだ写しが届いたら受ける。 */
  const hold = useRef<number | null>(null);
  const active = useRef(false);
  /** 押している途中の、始めた場所となぞった点。 */
  const trail = useRef<{
    x: number;
    y: number;
    moved: boolean;
    points: FramePoint[];
    /** 押したときに見えていた写しの番号 (無ければ付けない)。 */
    seen: { frame_seq?: number };
  } | null>(null);

  const showFrame = useCallback((url: string | null) => {
    if (frameUrl.current) URL.revokeObjectURL(frameUrl.current);
    frameUrl.current = url;
    setFrame(url);
  }, []);

  /** 確認画面でなくなった: 出している写しと、待っている返事・操作を捨てる。 */
  const dropFrame = useCallback(() => {
    shown.current = asked.current;
    active.current = false;
    pending.current = [];
    hold.current = null;
    refusing.current = null;
    trail.current = null;
    setPressed(null);
    setRefused(null);
    setLate(null);
    showFrame(null);
  }, [showFrame]);

  const loadFrame = useCallback(async () => {
    const mine = ++asked.current;
    loading.current += 1;
    let next: AssistFrame;
    try {
      next = await readAssistFrame(id, authRef.current);
    } catch (e) {
      const expired = e instanceof ApiError && e.status === 401;
      lateReason.current = expired
        ? 'ログインの期限が切れました。ページを開き直してください'
        : reasonOf(e, '');
      return;
    } finally {
      loading.current -= 1;
    }
    // 後から頼んだ写しが先に出ていたら、古い写しで上書きしない。
    if (mine <= shown.current) return;
    shown.current = mine;
    arrivedAt.current = Date.now();
    lateReason.current = '';
    if (refusing.current !== null && mine > refusing.current) refusing.current = null;
    setLate(null);
    if (hold.current !== null && mine > hold.current) {
      hold.current = null;
      setPressed(null);
    }
    frameSeq.current = next.seq;
    showFrame(URL.createObjectURL(next.blob));
  }, [id, showFrame]);

  useEffect(() => {
    if (!waiting) return;
    active.current = true;
    arrivedAt.current = Date.now();
    void loadFrame();
    const timer = window.setInterval(() => {
      if (loading.current === 0) void loadFrame();
      if (Date.now() - arrivedAt.current > FRAME_LATE_MS) setLate(lateReason.current);
    }, FRAME_MS);
    return () => {
      window.clearInterval(timer);
      dropFrame();
    };
  }, [waiting, loadFrame, dropFrame]);

  // ── 操作: した順に 1 つずつ渡す。返りを待つ間に続けて打った文字は、1 つにまとめる。
  // 断られたら、後ろの操作は捨てる (欄を押せていないまま、文字だけを渡さない)。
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
      } catch (e) {
        const dropped = pending.current.length > 0;
        pending.current = [];
        if (active.current) {
          refusing.current = asked.current;
          setRefused({ text: refusalText(e), dropped });
        }
      }
      // これより後に頼む写しが届いたら、次の押す・なぞるを受ける。
      if (hold.current === Infinity && pending.current.every(isTyping)) {
        hold.current = asked.current;
      }
      void loadFrame();
    }
    sending.current = false;
  };
  const press = (input: AssistInput, at: FramePoint) => {
    hold.current = Infinity;
    refusing.current = null;
    setPressed(at);
    setRefused(null);
    void send(input);
  };

  const imgRef = useRef<HTMLImageElement>(null);
  const frameSize = () => ({
    width: imgRef.current?.naturalWidth || got?.width || 0,
    height: imgRef.current?.naturalHeight || got?.height || 0,
  });
  const pointOf = (e: PointerEvent): FramePoint | null => {
    const size = frameSize();
    if (!imgRef.current || !size.width || !size.height) return null;
    return toFramePoint(e.clientX, e.clientY, imgRef.current.getBoundingClientRect(), size);
  };

  const onPointerDown = (e: PointerEvent<HTMLImageElement>) => {
    const p = pointOf(e);
    // 2 本目の指と、前に押した分の写しを待つ間は受けない。
    if (e.isPrimary === false || e.button !== 0 || !p || hold.current !== null) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const seen = frameSeq.current === undefined ? {} : { frame_seq: frameSeq.current };
    trail.current = { x: e.clientX, y: e.clientY, moved: false, points: [p], seen };
  };
  const onPointerMove = (e: PointerEvent<HTMLImageElement>) => {
    const t = trail.current;
    const p = t && pointOf(e);
    if (e.isPrimary === false || !t || !p) return;
    if (Math.hypot(e.clientX - t.x, e.clientY - t.y) >= DRAG_PX) t.moved = true;
    t.points.push(p);
  };
  const onPointerUp = (e: PointerEvent<HTMLImageElement>) => {
    if (e.isPrimary === false) return;
    const t = trail.current;
    trail.current = null;
    if (!t) return;
    const [x, y] = t.points[0] as FramePoint;
    if (!t.moved) {
      press({ type: 'click', x, y, ...t.seen }, [x, y]);
      return;
    }
    const last = pointOf(e);
    const points = thinPoints(last ? [...t.points, last] : t.points);
    press({ type: 'drag', points, ...t.seen }, points.at(-1) as FramePoint);
  };

  const onKeyDown = (e: KeyboardEvent) => {
    // 変換中の文字・ショートカット・Shift+Tab (写しの外へ出る) は渡さない。
    if (e.nativeEvent.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'Tab' && e.shiftKey) return;
    // 打つたびに写しが変わるので、続けて打てるように番号は付けない。
    const typed = e.key.length === 1;
    if (!typed && !KEYS.has(e.key)) return;
    e.preventDefault();
    if (refusing.current !== null) {
      setRefused((was) => was && { ...was, dropped: true });
      return;
    }
    // 全角の空白だけは半角にする (カイポケへ渡せず、まとめた文字ごと落ちるため)。
    if (typed) void send({ type: 'text', text: e.key === '\u3000' ? ' ' : e.key });
    else void send({ type: 'key', key: e.key });
  };

  if (!waiting) {
    return (
      <div>
        <Preparing connecting={waited.current} />
        {status.isError && <Trouble>{LINK_TROUBLE}</Trouble>}
      </div>
    );
  }
  const left = got?.remainingSec;
  const size = frameSize();
  const trouble =
    (refused && `${refused.text}${refused.dropped ? '続けてした操作も渡していません。' : ''}`) ??
    (late !== null
      ? `写しが届いていません。自動で取り直しています。${late && `理由：${late}。`}`
      : status.isError
        ? LINK_TROUBLE
        : null);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 text-sm">
        <p data-testid="kaipoke-assist-remaining">
          {left == null
            ? '確認画面が出ています'
            : `残り ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`}
        </p>
        {pressed && <p role="status">渡しています…</p>}
      </div>
      {frame ? (
        <div
          role="application"
          aria-label="カイポケの確認画面の写し。ここで押す・なぞる・文字を打つ操作をします"
          tabIndex={0}
          onKeyDown={onKeyDown}
          className="relative mx-auto w-fit max-w-full outline outline-1 outline-border-default focus:outline-2 focus:outline-brand-primary"
        >
          {/* eslint-disable-next-line @next/next/no-img-element -- 保存しない写し (blob) */}
          <img
            ref={imgRef}
            src={frame}
            alt="カイポケの確認画面の写し"
            draggable={false}
            className="block h-auto max-h-[max(10rem,calc(90dvh-21rem))] w-auto max-w-full touch-none select-none"
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={() => {
              trail.current = null;
            }}
            data-testid="kaipoke-assist-frame"
          />
          {pressed && size.width > 0 && size.height > 0 && (
            <span
              aria-hidden
              data-testid="kaipoke-assist-mark"
              className="pointer-events-none absolute h-5 w-5 -translate-x-1/2 -translate-y-1/2 animate-pulse rounded-full border-2 border-brand-primary"
              style={{
                left: `${((pressed[0] + 0.5) / size.width) * 100}%`,
                top: `${((pressed[1] + 0.5) / size.height) * 100}%`,
              }}
            />
          )}
        </div>
      ) : (
        <p className="py-8 text-center text-sm text-text-muted">
          確認画面が出ました。写しを取っています…
        </p>
      )}
      {/* いつも 1 行分を空けておく (知らせが出たときに写しが動いて、押す場所がずれないように)。 */}
      <div className="min-h-5">
        {trouble ? (
          <Trouble>{trouble}</Trouble>
        ) : (
          <p className="text-xs leading-5 text-text-muted">
            キーボードで写しの外へ出るときは、Shift キーを押しながら Tab キーを押します。
          </p>
        )}
      </div>
    </div>
  );
}

const LINK_TROUBLE = 'やり取りが途切れています。自動でつなぎ直しています。';

function Trouble({ children }: { children: string }) {
  return (
    <p role="status" className="text-sm text-warning-strong">
      {children}
    </p>
  );
}
