/**
 * 確認を通してつなぐ (設計 kaipoke-human-check-design-2026-12-26 案 B) の API。
 *
 * 確認を通すのは人だけ。ここは、管理者がした操作と確認画面の写しを、そのまま運ぶだけにする。
 */
'use client';

import { ApiError } from '@/lib/api-client';
import { fetcher, refreshAccessToken } from '@/lib/api/fetcher';

/** 返事をこれより長く待たない (ミリ秒)。サーバーは 35 秒で切るので、固まったのは途中の通信だけ。 */
const TIMEOUT_MS = 40_000;
const timeLimit = () => AbortSignal.timeout(TIMEOUT_MS);

const BASE = '/api/v1/integrations/human-check/assist';

export type AssistState =
  | 'starting'
  | 'waiting_human'
  | 'passed'
  | 'failed'
  | 'expired'
  | 'cancelled';

export interface AssistRead {
  assistId: string;
  state: AssistState;
  reason?: string | null;
  /** 残り時間 (秒)。サーバーが引き算して渡す (PC の時計に頼らない)。 */
  remainingSec?: number | null;
  width?: number | null;
  height?: number | null;
}

export type FramePoint = [x: number, y: number];

/** frame_seq = 押したときに見えていた写しの番号。画面が変わっていたら 409 で断られる。 */
export type AssistInput =
  | { type: 'click'; x: number; y: number; frame_seq?: number }
  | { type: 'drag'; points: FramePoint[]; frame_seq?: number }
  | { type: 'text'; text: string }
  | { type: 'key'; key: string };

export interface AssistAuth {
  accessToken: string | null;
  refreshToken: string | null;
}

export const startAssist = (auth: AssistAuth) =>
  fetcher<AssistRead>(`${BASE}/start`, { method: 'POST', ...auth });

export const readAssist = (id: string, auth: AssistAuth) =>
  fetcher<AssistRead>(`${BASE}/${id}`, { signal: timeLimit(), ...auth });

export const sendAssistInput = (id: string, input: AssistInput, auth: AssistAuth) =>
  fetcher<null>(`${BASE}/${id}/input`, {
    method: 'POST',
    body: JSON.stringify(input),
    signal: timeLimit(),
    ...auth,
  });

/** やめる。ページを離れるときも届くように keepalive で送る。先に通っていたら passed が返る。 */
export const cancelAssist = (id: string, auth: AssistAuth) =>
  fetcher<AssistRead>(`${BASE}/${id}/cancel`, { method: 'POST', keepalive: true, ...auth });

export interface AssistFrame {
  blob: Blob;
  /** 写しの番号。古い RPA では無い。 */
  seq?: number;
}

/** 確認画面の写し。取れないときは ApiError (body に理由)。401 は fetcher と同じく 1 回だけ取り直す。 */
export async function readAssistFrame(id: string, auth: AssistAuth): Promise<AssistFrame> {
  const signal = timeLimit();
  const get = (token: string | null) =>
    fetch(`${BASE}/${id}/frame`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      cache: 'no-store',
      signal,
    });
  let res = await get(auth.accessToken);
  if (res.status === 401 && auth.refreshToken) {
    const tokens = await refreshAccessToken(auth.refreshToken, signal);
    // 取り直しが時間切れなら、ログインの期限切れとは言わない。
    if (!tokens) signal.throwIfAborted();
    if (tokens) res = await get(tokens.accessToken);
  }
  if (!res.ok) {
    throw new ApiError(`API ${res.status}`, res.status, await res.json().catch(() => null));
  }
  const seq = res.headers.get('X-Frame-Seq');
  const blob = await res.blob();
  return seq !== null && /^\d+$/.test(seq) ? { blob, seq: Number(seq) } : { blob };
}
