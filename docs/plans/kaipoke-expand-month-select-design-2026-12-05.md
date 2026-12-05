# 月の展開：月を選び、結果（飛ばした方の一覧）を出す — 設計（2026-12-05）

## 1. 目的
月の展開（カイポケの週間パターンを月の予定へ書き出す）を、RPA から直接の送信（PlaywrightTest1 の旗 `engine.expand=http`）へ切り替える準備をする。

- 展開する月は画面で選ぶ。選べるのは **来月〜いまの月＋3 か月**（JST）。いまの月と過ぎた月は選べない（PO 12/5。カイポケの月の選びも 3 か月先まで）。
- 直接の送信では、その月に予定の行がもうある方は送らない（`status=exists`・`reason=rows_present`）。PO 12/5 の決定どおり、その方は飛ばして一覧で知らせ、事業所が要ると判断したときだけ 1 名ずつ上書きして展開する。
- 今は `/api/expand` が同期（RPA 約 40 秒/人・直接 約 6 秒/人・126 名）で、らく助は 25 秒で打ち切り、結果を取りに行かない。結果を取れるようにする。

## 2. 変えるところ

### 2-1. RPA サーバー（PlaywrightTest1・ブランチ feat/expand-async）
- `POST /api/expand` に `async: true`（任意）と `job_id`（任意・相関 ID）を足す。`async` のときはスレッドで走らせ、すぐ `{success, async: true, status: "started", job_id, month}` を返す。`async` が無いときは今までどおり同期。
- `GET /api/expand/result`：`status` は `running` / `completed` / `failed` / `no_result`。`job_id` と `month` をエコーバック。`completed` は `result`（`users[]` を含む）を返す。
- 月・mode・user_ids・limit の守り、`current_task` / `connector_busy` の排他（409）、お名前を書かない記録は今のまま。結果を置いてから `current_task` を空ける（間のポーリングが `no_result` を見ないため）。
- （12/5 レビュー）`async` は真偽値の `true` のときだけ（`"false"` などの文字列では async にしない）。スレッドの中は try/finally で、BaseException でも結果（`expand_interrupted`）を置いて `current_task` を空ける。同期で走らせたときも `expand_result_store` を初期化し、結果・失敗を置く（`/result` が前の async の結果を返さないため）。

### 2-2. API（CareFlow backend）
`POST /api/v1/integrations/expand`
- 入力：`month`（必須）・`mode`（任意：`skip_existing` / `overwrite`）・`userIds`（任意：利用者の内部 ID の並び・最大 200）。`dryRun: true` は 422（展開に試しの段は無い）。
- `month` は来月〜いまの月＋3 か月（JST）でなければ 422。日本語の理由を返す。
- RPA へは `{month, async: true, job_id, mode?, user_ids?, credentials}` を送る。
  - 返りに `async: true` があれば、ジョブの `params.async=true` にして 202 running。
  - 25 秒の打ち切り（504）は **古い RPA**（async を知らず同期で走っている）とみなし、今までどおり running（結果は分からないまま、ライブモニターの決着に任せる）。
  - RPA の 400（月・mode の断り）は 400 でそのまま理由を返す（今は 502）。
  - （12/5 レビュー）送る前の失敗（RPA の 4xx の断り・RPA につながらない＝`httpx.ConnectError`）は、ジョブを failed にし `result_summary.not_started=true` を付ける。カイポケには何も書いていない。接続の後の 502・500 などは、送ったかもしれないので付けない。
  - （12/5 レビュー）月全体（`userIds` なし）で、その月が展開済み、または前に展開を始めて途中で止まっている（not_started でない failed）ときは、`confirmReexpand: true` が無ければ 409 で断る（RPA には送らない）。画面は確認の画面で押した後に `confirmReexpand: true` を送る。1 名ずつの上書きは対象外（確認の画面で確かめる）。

`GET /api/v1/integrations/expand-status?month=`（応答に足すもの。既存の `expanded`・`expandedAt`・`jobId` は保つ）
- 呼ばれるたびに、走っている async の展開ジョブ（どの月でも）を `/api/expand/result` で決着させる。
  - `job_id` が合う `completed` → completed・`result_summary.result` に結果（`users[]` を含む）を入れる。`failed` → failed・理由。
  - `job_id` が違う（RPA の再起動・別の展開）→ 2 分を過ぎたら completed・`result_unknown`。
  - （12/5 レビュー）`job_id` は合うのに `no_result` など結果が無い → 180 分を過ぎたら completed・`result_unknown`（いつまでも走っている扱いにしない）。`running` は待つ。
  - 404（古い RPA）→ 何もしない（今までどおりライブモニターの決着に任せる）。
- 返すもの：`jobStatus`（月全体の最後のジョブ）・`running`（月全体または 1 名ずつのジョブが走っているか）・`engine`・`mode`・`counts`（新しく展開・上書き・予定があるので飛ばした・パターンなし・失敗・分からない・送っていない）・`users[]`（`index, name, userId, status, reason, message`）・`error`・`resultUnknown`・`stopped`・`stopReason`・`notVisitedCount`・`runningUserIds`（1 名ずつの上書きが走っている方）。
- 1 名ずつの上書き（`userIds` 付きのジョブ）は、月全体のジョブより後のものを `userId` で一覧に重ねる（その方の行を新しい結果に差し替え、数え直す）。
- `expanded` は月全体のジョブ（`userIds` なし）が completed / running / pending のときだけ true にする（1 名ずつの上書きだけでは「展開済み」にしない）。
- （12/5 レビュー）送る前に断ったジョブ（`not_started`）は「最後の結果」（`jobStatus`・`users`・`counts`）に選ばない。前の本当の結果を見せ続ける。いちばん新しいジョブが not_started なら `notStarted=true`・`notStartedError`（理由）・`notStartedUserIds` を返す。
- （12/5 レビュー）`interrupted`：展開済みのジョブが無く、月全体のジョブで not_started でない failed がある（始めて途中で止まった・一部を書いたかもしれない）とき true。

ライブモニターの決着（`_reconcile_latest_job`）：`params.async=true` の展開は 180 分まで閉じない（expand-status が決着させる）。180 分を過ぎた残骸は閉じるが、`result_unknown` だけを付ける（そこに来る apply / export の結果は別の処理のものなので取り込まない・12/5 レビュー）。古い RPA の展開（async なし）は今までどおり。

（12/5 レビュー）async の展開の決着（`_settle_async_expand_jobs`）は expand-status だけでなく、ライブモニター（`GET /live`）と定期 cron（`POST /reconcile-jobs`）でも呼ぶ。画面で月を開いていなくても決着する。

### 2-3. 画面（カイポケ連携・送る側 ①）
- 「表示中の週の月」をやめ、月の選び（来月〜＋3 か月の 3 つ）を置く。既定は来月。
- 状態：まだ／展開中（進み：数秒ごとに読み直す）／済み（結果の数）／失敗。
- 確認の画面：「展開には試しの段がありません。押すとすぐカイポケに書きます。」・対象の月・予定の行がある方は飛ばすこと（直接の送信のとき）・RPA のときは上書きになること・所要時間の目安。
- 結果の欄：数（新しく展開・上書き・予定があるので飛ばした・パターンなし・失敗・分からない・送っていない）と、状態ごとの利用者の一覧（理由をふつうの言葉で）。
- 「予定があるので飛ばした」方には 1 名ずつ［上書きして展開］。押すと確認の画面（その方のその月の予定の行をパターンで置き換える。手で足した予定も消える）→ `mode=overwrite`・`userIds=[その方]`。
- 旗が rpa でも、RPA が返す `users[]` で同じ欄を出す（RPA は userId を返さないので上書きのボタンは出ない）。
- 済みの月を月全体でもう一度展開するボタンは、今と同じく控えめな「再展開」とし、確認の画面で上書きの注意を出す。確認の後は `confirmReexpand: true` を送る。
- （12/5 レビュー）送る前に断られたとき（`notStarted`）は「送っていません（カイポケには何も書いていません）：理由」を出す。前の結果の欄はそのまま出す。
- （12/5 レビュー）途中で止まった月（`interrupted`）は、まだの月に見せず「この月は前に展開を始めて途中で止まっています。もう一度押すと上書きになることがあります」を出す。［この月を展開する］の確認の画面にも同じ注意を出し、`confirmReexpand: true` を送る。
- 文字は add-visit-anywhere-design §3-5 に合わせる（本文 14px・注記 12px・11px 以下は使わない・確認の画面は `max-w-2xl`）。

### 2-4. DB
変えない（migration なし）。結果は既存の `kaipoke_jobs.result_summary`（JSON）と `params`（JSON）に入れる。

## 3. 試験の観点
- RPA：async で started がすぐ返る／走っている間は result が running・別の展開は 409／完了で completed と users／例外で failed／async のない同期は今のまま／月の断りは async でも 400。
- backend：月の範囲（いまの月・過ぎた月・＋4 か月は 422、来月・＋3 か月は通る）／dryRun true は 422／RPA へ async・job_id・mode・user_ids を送る／RPA が async を返す→params.async／504 は従来どおり running／RPA の 400 は 400／expand-status が result を決着させ users と counts を返す／job_id 違い・no_result／404 で何もしない／1 名の上書きが一覧に重なる／expanded は月全体のジョブだけ／reconcile が async の展開を閉じない。
- frontend：月の選びが 3 つだけ／確認の文言／走っている間の表示／数と一覧／飛ばした方の［上書きして展開］が mode overwrite・userIds で送る／rpa の結果でも一覧が出る。
- 12/5 レビューの追加：RPA の async は `true` だけ・BaseException でも空ける・同期の結果も `/result` に置く／`/live` と `/reconcile-jobs` が async の展開を決着させる／180 分を過ぎた残骸に別の処理の結果を入れない／job_id が合う no_result は 180 分で閉じる／送る前の断り（400・接続の失敗）は not_started で前の結果を残す・接続の後の 502 は interrupted／途中で止まった月と展開済みの月は confirmReexpand なしで 409・付ければ通る・1 名ずつは通る／画面の「送っていません」・途中で止まった注意・confirmReexpand を送る。

## 4. リスク
- 展開は書き込みで、試しの段が無い。確認の画面で明示し、月は来月以降に限る。
- RPA が古いまま（async を知らない）だと今までどおりの動き（結果は分からない）。RPA の feat/expand-async を先に本番へ置く。
- RPA は 1 枠。`/api/expand/result` は最後の展開の結果だけを持つ。`job_id` で取り違えを防ぐ。RPA の再起動で結果が消えたら「結果が分からない」として出す（書いたかどうかは CSV で確かめる）。
- 利用者のお名前が `kaipoke_jobs.result_summary` に入る（既存の反映の明細と同じ扱い・外へは出さない）。
- 旗が rpa のまま月全体を展開すると、全員の予定が上書きされる（今と同じ）。画面の確認で、どちらの道かを出せないため（展開の前は旗が分からない）、上書きの可能性を書く。

## 5. 旗を http へ切り替える手順（PO の了承の後）
1. PlaywrightTest1 の feat/expand-async を main へ取り込み、本番へ置く（`git pull` の後に `docker compose up -d --force-recreate kaipoke-api`）。
2. らく助の feat/expand-month-select を develop → 本番へ（migration なし）。
3. 本番の `/api/expand/result` が `no_result` を返すことを確かめる。
4. `/api/config` の POST で `engine.expand` を `http` にする（すぐ効く。戻すときは `rpa`）。
5. 画面で来月以降の月を選んで展開 → 結果の一覧を見る → 飛ばした方を確かめ、要る方だけ 1 名ずつ上書き。
6. 送った後にその月の予定の CSV を取り、パターンと合っているかを比べる（初めの数回）。
