# 探す欄と「1 人を選ぶ」部品をそろえる — 設計（2026-12-05）

## 1. 目的
一覧の画面ごとに、探す欄の場所・太さ・印・消し方・かなの扱いがばらばらで、使う人が迷う。PO の決定（12/5）に沿って、次の 3 つをそろえる。

- (A) 一覧の画面は、同じ形の探す欄を 1 つ使う（左端・太さ h-10・虫めがねの印・× で消す・300 ms 待って絞る・かなの違いを気にしない）。
- (B) 「1 人を選ぶ」部品（`components/ui/combobox.tsx`）を 1 か所で合わせ、患者様・スタッフ・拠点の選択がすべて良くなるようにする。
  - いまは一度選ぶと外せない。絞り込みの用途では × と「すべて」で外せるようにし、選んだ方をもう一度押しても外れるようにする。
  - 候補はラベルとは別に「探す文字」（ふりがな・コード）を持ち、かなの違いを気にせず当てる。
- (C) 訪問記録（打刻履歴・音声記録）では、患者様を選ぶ部品を 1 つにする。探す欄は残すが、患者様の名前には当てない。

## 2. 変える場所

### 2-1. 共通の部品
- `frontend/lib/search-normalize.ts`（新規）：`normalizeForSearch`（NFKC・空白を除く・ひらがな→カタカナ・小文字）と `matchesSearchText(query, fields)`。`components/tasks/taskFormat.ts` の `normalizeForTaskSearch` はここへ移し、同じ名前で引き続き使えるようにする。
- `frontend/components/ui/search-input.tsx`（新規）：`SearchInput`。
  - 見た目：`relative flex-1 min-w-[220px]` の箱に、`left-3` の虫めがね・`pl-9`・`h-10` の入力・文字があるときだけ右に × ボタン。
  - 動き：`value`（絞り込みに使っている文字）と `onChange`（300 ms 待ってから呼ぶ）。× は待たずに `''` を流す。`debounceMs={0}` なら打つたびにすぐ呼ぶ（画面の側で待ちを持っているとき用）。外から `value` が変わったら（「絞り込みを解除」など）入力も合わせる。
  - `size="sm"`（h-8・文字 13px）で、訪問記録の小さめの並びにも置ける。
- `frontend/components/ui/combobox.tsx`（単一選択）：
  - `ComboboxOption.keywords?: string`（ラベルとは別の探す文字）。絞り込みは `label + keywords` を `normalizeForSearch` でそろえて部分一致。
  - `clearable?: boolean` と `clearLabel?: string`（既定「すべて」）。clearable のとき、値があれば中に × ボタン、候補の先頭に clearLabel の項目。どちらも `onChange('')`。
  - 選んだ方をもう一度押すと外れる（clearable のときだけ。必ず選ぶ欄では外さない）。
- `PatientCombobox`：ふりがな・コードを `keywords` に入れる。`clearable` / `clearLabel` を渡せるようにする。患者様の一覧の取り方（`usePatients`）は `kana` を既に返すので、API は変えない。
- `StaffCombobox`：ふりがな・コードを `keywords` に入れる。今の `clearLabel`（先頭の「全員」）は、新しい `clearable` の仕組みに乗せ替える（見た目・動きは同じ。値があると × も出る）。
- `OfficeCombobox`：変えない（住所はもうラベルに入っている）。かなの違いを気にしない当て方は `Combobox` の変更でそのまま効く。外せる形が要る画面は今は無い。

### 2-2. 画面（A：探す欄）
| 画面 | ファイル | 変えること |
|---|---|---|
| スタッフマスタ | `app/(app)/staff/page.tsx` | 探す欄を `SearchInput` に。文言「氏名・カナ・コードで検索」。氏名・カナ・コードにかなの違いを気にせず当てる |
| 患者マスタ | `app/(app)/patients/page.tsx`・`lib/queries/patients.ts` | grid をやめ、スタッフマスタと同じ `flex flex-wrap items-center gap-3`。左端に `SearchInput`、右に h-10 の選択・並び順。絞り込みは `normalizeForSearch` で氏名・カナ・コード |
| やること | `app/(app)/tasks/page.tsx` | 「患者様・やることで検索」を左端へ。その右に状態の札、看護師（h-10）、件数。当てる先は今のまま（患者様の名前・ふりがな・やること名・伝言） |
| ユーザー管理 | `app/(app)/admin/users/page.tsx` | `SearchInput` に（探すのはサーバーの `q` のまま。300 ms 待つので打つたびの読み込みが減る） |
| 拠点マスタ | `app/(app)/offices/page.tsx` | `SearchInput` に（サーバーの `q` のまま） |

### 2-3. 画面（B：1 人を選ぶ）
| 画面 | 変えること |
|---|---|
| 訪問記録・打刻履歴（`VisitHistoryTab.tsx`） | 患者様の選択を clearable（「患者: すべて」） |
| 訪問記録・音声記録（`RecordsFilterBar.tsx`） | 同上 |
| 申請の確認（`admin/pending-requests/page.tsx`） | スタッフの選択を clearable に。患者様 ID（UUID）を打つ欄を `PatientCombobox`（clearable・休止中の方も出す）に置き換える |
| やることを足す（`AddTaskDialog.tsx`）・記録の詳細（`RecordDetailDialog.tsx`） | 必ず選ぶ欄なので「すべて」は出さない。ふりがなで探せるようになる（部品の変更で自然に） |

### 2-4. 画面（C：訪問記録の患者様の部品を 1 つに）
- 打刻履歴の探す欄：文言を「看護師名で検索」に（探す欄の文言は全画面「〜で検索」にそろえる）。
- 音声記録の探す欄：文言を「要約・スタッフ名で検索」に。
- 探す欄を左端に寄せ、`SearchInput`（`size="sm"`）にする。訪問記録の変更は絞り込みの並びの中だけにする（feat/daily-sync が同じ画面に送るボタンを足しているため）。

### 2-5. API（backend）
- `GET /api/v1/visit-recordings` の `q`：患者様の名前に当てるのをやめる（要約・文字起こし・スタッフ名は残す）。らく助エージェントは音声記録を `patient_id` で引いているので影響しない。試験 `test_list_q_matches_patient_staff_summary_and_transcript` を合わせる。
- `GET /api/v1/visit-history` の `q`：**変えない**。らく助エージェントのスキル（`agent/.claude/skills/rakusuke-ask/SKILL.md`・`references/questions.md` の 17）が `q=山本` で患者様を引く使い方を書いており、本番のエージェントの答えが変わるため。画面は新しい `staff_q`（予定の担当・打刻者の名前だけに当てる。2 文字未満は無視・`q` と同じそろえ方）を送り、患者様の名前には当てない。エクセル・A4 の出力も同じ条件に乗る。エージェント側を `patient_id` に寄せてから `q` を変えるかは PO に聞く。

## 3. 試験の観点
- `search-normalize`：全角・半角、ひらがな／カタカナ、空白、大文字・小文字。
- `SearchInput`：300 ms 待ってから呼ぶ・続けて打つと最後の 1 回だけ・× で即座に空・外から値が変わると入力も合わせる・`debounceMs=0` ですぐ呼ぶ。
- `Combobox`：keywords（ひらがなでカナのふりがなに当たる）・clearable の × と「すべて」で `''`・選んだ方をもう一度押すと外れる・clearable でないときは外れない。
- `PatientCombobox` / `StaffCombobox`：keywords にふりがな・コードが入る・clearLabel が今までどおり出る。
- やること：探す欄が並びの左端にある（状態の札・看護師より前）。
- 訪問記録：患者様を選ぶ部品は 1 つ・探す欄の文言が患者名を含まない。
- 申請の確認：患者様 ID の欄が無く、患者様の選択がある。
- backend：音声記録の `q` が患者名に当たらない・要約／文字起こし／スタッフ名には当たる。
- `pnpm tsc --noEmit`・`pnpm lint`・`pnpm build`。

## 4. リスク
- 患者マスタの絞り込みの形が変わる（`toLowerCase` → `normalizeForSearch`）。空白を除くので「大髙 美穂」でも「大髙美穂」でも当たる。今までより当たりが増える向きの変更で、減ることは無い（英字・数字のコードも NFKC＋小文字で当たる）。
- `Combobox` は多くの画面で使っている。単一選択で `clearable` を渡さない画面は、選び直し以外の動き（もう一度押して外れる）を起こさない。複数選択は変えない。
- `StaffCombobox` の clearLabel は、いまは擬似の候補（`__clear__`）。新しい仕組みに替えても `onChange('')` を呼ぶのは同じ。
- 訪問記録は feat/daily-sync と同じファイルを触る。絞り込みの並びの中だけに抑える。
- 打刻履歴の `q` は患者名にも当たったまま（エージェント用・2-5）。画面は `staff_q` を使う。
- 訪問記録の 2 つの探す欄は、待ち（300ms）と「2 文字から」の決まりを画面の側に残し、`SearchInput` は `debounceMs={0}` で使う。× で消したとき・消して空になったときは、待たずに一覧を全件へ戻す（`SearchInput` も同じ）。
