/**
 * カイポケ連携ジョブの op 辞書 — 表示ラベルと「報告書の対象か」の単一ソース。
 *
 * これまで FE の 2 箇所 (KaipokeConsole の JOB_OP_LABELS / useInbound の
 * INBOUND_APPLY_OP_LABELS) に散っていた辞書をここへ集約する
 * (sync-result-report-design.md §5「op ラベル辞書を lib/kaipokeOps.ts に一本化」)。
 *
 * REPORTABLE_OPS = 連携結果レポート (GET …/jobs/{id}/report) の対象 op。
 * 実書込を行う 6 op のみ。プレビュー・export・expand は対象外 (ボタンを出さない)。
 */

/** params.op → 現場の言葉 (正典)。ジョブ一覧の「内容」列とレポートで使う。
 *  画面ごとの言い回しは下の override マップで差し替える (PO に見えている文言は変えない)。 */
export const KAIPOKE_OP_LABELS: Readonly<Record<string, string>> = {
  // 送信 (らく助 → カイポケ)
  apply: '訪問をカイポケへ送信',
  'events-outbound': 'イベントをカイポケへ送信',
  // 取込 (カイポケ → らく助)
  'apply-inbound': 'カイポケの差分を取込',
  'smart-apply': 'カイポケから取込（自動判別）',
  'replace-inbound': 'カイポケから置換取込',
  'apply-events': 'イベントを取込',
  // 計算・プレビュー (実書込なし)
  'diff-local': '差分計算',
  'diff-inbound': '取込差分計算',
  'events-preview': 'イベント取込プレビュー',
  'smart-preview': '取込プレビュー',
  // RPA 単体オペ
  export: 'カイポケ現況の取得',
  expand: '月間展開',
  diff: '差分計算(RPA)',
  'login-test': '接続テスト',
  'plan-actual-compare': '予実比較（月）',
};

/** 連携の画面「仕組みのようす」の「最近やったこと」の言い回し (設計 renkei-page-redesign §6 の言葉の表)。
 *  書く操作には向きの記号 (⇧ カイポケへ・⇩ らく助へ) を付け、読むだけの操作には付けない。
 *  「反映」「差分」「プレビュー」「RPA」などの言葉は使わない。 */
export const RECORD_OP_LABELS: Readonly<Record<string, string>> = {
  apply: '⇧ カイポケへ送る',
  'events-outbound': '⇧ イベントをカイポケへ送る',
  'apply-inbound': '⇩ カイポケから取り込む（変わった分）',
  'smart-apply': '⇩ カイポケから取り込む',
  'replace-inbound': '⇩ 入れ替えて取り込む',
  'apply-events': '⇩ イベントを取り込む',
  'diff-local': 'カイポケを読んで確かめる（送る前）',
  'diff-inbound': 'カイポケを読んで確かめる（取り込む前）',
  'events-preview': 'イベントを読んで確かめる',
  'smart-preview': 'カイポケを読んで確かめる（取り込む前）',
  export: 'カイポケの予定を読む',
  expand: '⇧ 月を展開する',
  diff: 'カイポケを読んで確かめる',
  'login-test': '接続を確かめる',
  'plan-actual-compare': '予定と実績を見比べる',
};

/** 「最近やったこと」の 1 行の名前。辞書に無い op は「そのほかの操作」、op が無いジョブは向きだけ。 */
export function recordOpLabel(job: KaipokeJobLike | null | undefined): string {
  const op = jobOp(job);
  if (op) return RECORD_OP_LABELS[op] ?? 'そのほかの操作';
  return job?.job_type === 'push' ? '⇧ カイポケへ送る' : 'カイポケを読む';
}

/** 「入れ替えて取り込む」の札の中の取り込みの記録の言い回し。 */
export const INBOUND_HISTORY_OP_LABELS: Readonly<Record<string, string>> = {
  'smart-apply': '取り込み',
  'replace-inbound': '入れ替えて取り込み',
  'apply-inbound': '取り込み（変わった分）',
};

/** 連携結果レポートを出せる op (実書込の 6 op)。 */
export const REPORTABLE_OPS: ReadonlySet<string> = new Set([
  'apply',
  'apply-inbound',
  'smart-apply',
  'replace-inbound',
  'apply-events',
  'events-outbound',
]);

/** ジョブの最小形 (KaipokeJob / LiveSnapshot.latestJob のどちらでも受けられる)。 */
export interface KaipokeJobLike {
  status?: string | null;
  job_type?: string | null;
  params?: Record<string, unknown> | null;
}

/** params.op を安全に取り出す (unknown レコードなので型を絞る)。 */
export function jobOp(job: KaipokeJobLike | null | undefined): string | null {
  const op = job?.params?.op;
  return typeof op === 'string' && op.length > 0 ? op : null;
}

/** op の表示ラベル。overrides → 正典 → op 名そのまま の順。op が無ければ null。 */
export function opLabel(
  op: string | null | undefined,
  overrides?: Readonly<Record<string, string>>,
): string | null {
  if (!op) return null;
  return overrides?.[op] ?? KAIPOKE_OP_LABELS[op] ?? op;
}

/** ジョブの表示ラベル。op が無ければ null (呼び出し側で job_type にフォールバック)。 */
export function jobOpLabel(
  job: KaipokeJobLike | null | undefined,
  overrides?: Readonly<Record<string, string>>,
): string | null {
  return opLabel(jobOp(job), overrides);
}

/** 予実比較 (月) の op。レポートは専用エンドポイント (…/plan-actual-report) を持つため
 *  REPORTABLE_OPS (jobs/{id}/report) には入れない。 */
export const PLAN_ACTUAL_OP = 'plan-actual-compare';

/** 予実比較ジョブか (状態は見ない — 呼び出し側で completed 等を判定する)。 */
export function isPlanActualJob(job: KaipokeJobLike | null | undefined): boolean {
  return jobOp(job) === PLAN_ACTUAL_OP;
}

/**
 * 画面を離れたので訪問の読み込みの待ち受け (ポーリング) をやめた、という印のエラー名。
 * ジョブそのものはサーバー側で続いており、画面へ戻れば再開できる。
 * 呼び出し側はこれを失敗として表示せず、後続の処理 (イベント取得など) も始めない。
 */
export const SMART_PREVIEW_DETACHED = 'SmartPreviewDetached';

export function isSmartPreviewDetached(e: unknown): boolean {
  return e instanceof Error && e.name === SMART_PREVIEW_DETACHED;
}

/** params.month (YYYY-MM) を安全に取り出す。形が違えば null。 */
export function jobMonth(job: KaipokeJobLike | null | undefined): string | null {
  const month = job?.params?.month;
  return typeof month === 'string' && /^\d{4}-\d{2}$/.test(month) ? month : null;
}

/** レポートボタンを出すか = 完了済み (成功/失敗) かつ対象 op。 */
export function isReportableJob(job: KaipokeJobLike | null | undefined): boolean {
  if (!job) return false;
  if (job.status !== 'completed' && job.status !== 'failed') return false;
  const op = jobOp(job);
  return op != null && REPORTABLE_OPS.has(op);
}
