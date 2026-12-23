# 一般（staff）も管理者と同じ範囲を見られるようにする — 設計（2026-12-20）

状態：了承済み（2026-12-20 PO）
追記：タスク管理は 2026-12-23 に「一般も見るだけ」へ改めた → `tasks-view-all-design-2026-12-23.md`

## 目的
事業所の要望。一般でログインすると、患者・スタッフ・ダッシュボード・訪問記録などが「本人の分だけ」になる。
編集はすべて禁止のまま、管理者と同じ範囲を見られるようにする。休み・勤務表も見るだけで開く。

## PO の決定（2026-12-20）
- 対象：一般の全員（人ごとの旗は作らない・migration なし）
- 見せる画面：ダッシュボード・スケジュール・受け入れ枠・訪問モニター・訪問記録・拠点・スタッフ・患者・休み・勤務表
- 患者様の訪問先の住所と Google マップのリンク：一般にも見せる（「住所は管理者だけ」の決まりを改める）
- 音声記録（音声・文字起こし・報告書）：全員の分を見せる（開いた記録は今までどおり監査ログに残す）
- 休み・勤務表：理由・申請中の一覧・Drive の勤務表のリンクも含め、すべて見せる（編集は不可）
- 打刻履歴の Excel・A4 の出力：一般にも全員分で許す
- 管理者だけのまま：保険証の住所、患者様の連絡先と SMS、スタッフの連絡先（本人の分は本人に見える今のまま）、NG スタッフ、
  監査ログ、連携（カイポケ）、タスク管理、お知らせの記録、機能の切り替え、申請履歴、ユーザー管理、QR の印刷、
  キャンセル見込みの判定（PUT）、カイポケ照合、エージェント

## 変える場所
### backend
- `core/deps.py`：閲覧の範囲を決める `can_view_all(user)`（admin・staff とも真）を足す。各 API の `user.role == "staff"` による
  本人への絞り込みを、この判定へ置き換える（将来、人ごとの旗にするときはここだけ変える）。
- 読み取りを一般に開く：dashboard（_staff_scope・staff-performance・cancel-rates・cancel-candidates の GET）、patients（一覧・詳細）、
  patient_fixed_visits、patient_same_address_links、staff（一覧・詳細）、staff_shifts、staff_overrides（overrides-week を含む）、
  staff_events、staff_event_defaults、staff_shift_confirmations、shift_requests（GET）、visits（一覧・詳細）、visit_history（一覧・Excel・A4）、
  visit_recordings（一覧・詳細・音声・報告書）、courses（一覧）、schedule_v2 の GET（weekday-staff-capacity・pfv-course-presence・schedule-health）、
  op_log/state、feasibility の GET、leave（month・kinmu-sheets・closed-days・pending の GET）、google_drive の状態の GET、
  訪問モニターの住所・位置のずれ・理由・調整した人の名前、受け入れ枠の理由の丸め。
- 伏せるのを残す：保険証の住所（_read_for_role）、スタッフの連絡先（本人以外）、患者様の連絡先・SMS、NG スタッフ（patient_ng_staff の GET を admin だけにする）、
  leave_kaipoke（カイポケ照合）の GET。
- 書き込み（POST/PUT/PATCH/DELETE）の `require_role("admin")` は変えない。読み取りと書き込みで共通の関所 2 か所を分ける：
  `visit_recordings._load_recording_or_404`（PATCH は本人だけのまま）、`shift_requests._check_staff_access`（POST は本人だけのまま）。
- 一般が今使える書き込み（QR 打刻・実績時刻を合わせる（本人分）・音声記録の登録/直し（本人分）・写真・休み/勤務の申請・やることの完了・通知の既読）は今のまま。
- QR で担当外の訪問を開いたときに中身を絞る仕組み（via_qr_capability）は、全体が見えるなら絞らない。

### frontend
- `lib/rbac.ts`：`canViewAll(role)` を足す（編集は `isAdminRole` のまま）。
- `lib/middleware-routing.ts`：`/admin/leave` を一般にも通す（ほかの /admin は管理者だけ）。
- `components/Sidebar.tsx`：休み・勤務表を一般にも出す。未処理の件数のバッジは管理者だけ。
- ダッシュボード：一般も管理者と同じ表示。キャンセル見込みの判定ボタンなど書き込みは出さない／押せない。
- スケジュール：データの取得条件を `canViewAll` に、編集は `canEdit` のまま。
- 訪問記録：打刻履歴の `staffScoped` を外す（まとめて退出は管理者だけのまま）。音声記録の一覧を全員分。
- 患者詳細：住所・マップのリンクを一般にも出す。保険証の住所・連絡先・SMS・NG スタッフは管理者だけのまま。
- 休み・勤務表：一般は「見るだけ」の形。承認・却下、マスの入力、まとめて入れる、事業所の休み、月の確定、Drive の設定、勤務表の作り直し、
  カイポケ照合を出さない（呼ばない）。勤務表のリンクは見せる。
- スマホ（/m）：自分の予定は staff_id を付けて呼んでいるので変わらない。患者を選ぶ一覧は全患者になる（了承済みの影響）。

## 試験の観点
- 一般で：全員分の一覧・詳細が返る（患者・スタッフ・訪問・打刻履歴・音声記録・休み・勤務表・ダッシュボード・コース）。
- 一般で：書き込みの API が 403 のまま（一覧の書き込みごとに 1 件、特に音声記録の PATCH（他人の分）と勤務の申請の POST（他人の分））。
- 一般で：保険証の住所・患者様の連絡先・スタッフの連絡先（他人）・NG スタッフ・カイポケ照合が見えない。
- 画面：一般で休み・勤務表が開き、操作のボタンが出ない。ほかの /admin は戻される。メニューの出し分け。
- 既存の「一般は本人だけ」を確かめる試験は、新しい決まりに合わせて書き換える（消すのではなく、全員分が返ることを確かめる形へ）。

## リスク
- 個人情報が届く範囲が広がる（全患者の訪問先の住所・音声記録・休みの理由）。PO が決めた。開いた音声記録は監査ログに残る。
- スマホで患者を選ぶ一覧が長くなる。
- 書き込みを開けてしまう取り違え：共通の関所を分け、書き込みが 403 のままであることを試験で固定する。
- 古いログインの印（JWT）でも role は同じなので、反映は画面の読み直しだけでよい。
