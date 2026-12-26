/**
 * 確認を通してつなぐ (設計 kaipoke-human-check-design-2026-12-26 案 B) の API。
 *
 * 確認を通すのは人だけ。ここは、管理者がした操作と確認画面の写しを、そのまま運ぶだけにする。
 */
'use client';

import { fetcher } from '@/lib/api/fetcher';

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
  fetcher<AssistRead>(`${BASE}/${id}`, { ...auth });

export const sendAssistInput = (id: string, input: AssistInput, auth: AssistAuth) =>
  fetcher<null>(`${BASE}/${id}/input`, {
    method: 'POST',
    body: JSON.stringify(input),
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

/** 確認画面の写し。まだ無い・読めないときは null (次の回でまた取る)。 */
export async function readAssistFrame(id: string, auth: AssistAuth): Promise<AssistFrame | null> {
  try {
    const res = await fetch(`${BASE}/${id}/frame`, {
      headers: auth.accessToken ? { Authorization: `Bearer ${auth.accessToken}` } : {},
      cache: 'no-store',
    });
    if (!res.ok) return null;
    const seq = res.headers.get('X-Frame-Seq');
    const blob = await res.blob();
    return seq !== null && /^\d+$/.test(seq) ? { blob, seq: Number(seq) } : { blob };
  } catch {
    return null;
  }
}
