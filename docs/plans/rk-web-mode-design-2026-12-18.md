# rk を「サーバーの鍵なし」で使う（RK_MODE=web）— 設計 2026-12-18

状態: 了承済み（12-18 PO「書き込みも一緒に作る」）

## 目的
事業所の管理者（最初は小林さん）の PC の Claude から、らく助のスキル（agent/.claude/skills）を使えるようにする。
今の rk は `RK_MODE=pc` で本番 VPS に root の SSH でつなぐため、管理者の PC には渡せない（root の鍵＝DB・秘密の値・他のコンテナまで触れる）。
本人のらく助のアカウントで、画面と同じ入口（https://carelink.kaipoke-api.net/api/v1）だけを使う rk を作る。

## 決めること（PO）
1. 読むだけで始めるか、書き込みも一緒に作るか。→ 書き込みも一緒に（下の「決まったこと」）。
2. SQL の集計（rk sql）の代わりをどうするか。
   - 案 A（おすすめ・段階 1）: web では rk sql を使わない。スキルは rk get（画面と同じ読み口）で答える。答えられない問いは「右下のエージェントで」と返す。
   - 案 B（後で）: backend に「名前つきの読み取り集計」を管理者だけの API として足す（アプリの変更・レビューが要る）。

## 決まったこと（12-18 PO）
- 書き込みも一緒に作る。SQL は案 A（web では使わない）。
- 書き込みの守り（web）: `--approved` は今と同じく必須。サーバーの控え（pg_dump）は取れないので、`rk backup` は web では「控えは取れない」と知らせたうえで印（kind=web・30 分有効）だけを runs/backups.jsonl に残す。`rk apply`・`rk undo` はこの印で通る（スキルの手順「backup → apply → verify」を変えずに済む）。
- 反映の前に、案の週を読み直して手元（runs/<run>/before.json）に残す。戻すのは rk の「元に戻す案」（rk undo）と画面の取り消し。
- 実行の記録に mode=web・ログインした人を残す。

## 変える場所
- rk/config.py: `RK_MODE` に `web` を足す。`RK_BASE_URL`（既定 https://carelink.kaipoke-api.net/api/v1・https だけ許す）。
- rk/session.py: web は `Http(RK_BASE_URL)` に直接つなぐ（SSH なし）。ログインと refresh は今の TokenManager をそのまま使う（本人の ID・パスワードは `~/.rakusuke/credentials.json`。15 分 5 回の締め出しの守りもそのまま）。
- web のとき断るもの: `rk sql`（「この PC では集計の SQL は使えません。画面と同じ読み口（rk get）で答えるか、右下のエージェントへ」）。ほかは使える（apply・undo・verify は上の守りつき）。
- 渡すもの: rk 一式（agent/rk・agent/tools・agent/sql は不要）、AGENTS.md・PERSONA.md、スキル 9 個、「web で使う」短い手引き（rk のどのコマンドが使えるか・使えないとき右下へ）。
- backend・frontend・DB は変えない（案 A のとき）。migration なし。

## 試験の観点
- web で rk whoami／rk get が本人のアカウントで通る（admin の権限の範囲）。
- web で rk sql が必ず断られる。rk backup は SSH も pg_dump も呼ばず、kind=web の印だけを残す。
- web の rk apply・undo は --approved と 30 分以内の印が無いと断る。反映の前に before.json を残し、実行の記録に mode=web と人を残す。
- web の印は pc・vps の apply では通らない（逆も同じ）。
- `RK_BASE_URL` に http や別のホストを入れたら断る。
- pc・vps・relay の今の動きが変わらない（今の試験を流す）。
- トークンの保存先が本人の PC の `~/.rakusuke` だけで、リポジトリや出力に出ない。

## リスク
- 読んだ患者様の予定・名前は、小林さんの PC の Claude（小林さんの Claude のアカウント）に渡る。右下のエージェントも Claude なので行き先は同じだが、アカウントが違う。PO の了承が要る。
- 管理者のアカウントで動くので、段階 2 で書き込みを開けると、画面と同じことは全部できる。控え（pg_dump）は取れないので、戻すのは rk の「元に戻す案」と画面の取り消しだけになる。
- スキルの多くは rk sql を前提に書かれている（week-check 14 か所・week-optimize 10 か所）。web では答えの幅が狭くなる。
- 最新のカイポケは読めない（らく助にある最後の写しだけ）。カイポケから取り直すのは右下のエージェントで。

## レビューの後の守り（12-18）
- 入口の許可リスト: `RK_BASE_URL` のホストは `carelink.kaipoke-api.net` だけ。ほかのホスト（試験の入口など）は `~/.rakusuke/web-hosts.json`（`{"hosts": [...]}`）に書いたときだけ通す。環境変数だけでは足せない。似た名前は断る。
- 転送（30x）: urllib は転送先へ Authorization を付けたまま行くので、web は転送に一切ついて行かず、日本語の誤りで止める。pc・vps も別の入口（scheme・ホスト・ポートが違う）への転送は断る（同じ入口への転送は今までどおり）。
- トークンの入口: `token.json` に `origin`（web は `web:<RK_BASE_URL>`、pc・vps は `server`）を書き、今の入口と違うトークンは使わない。`origin` の無い古いものは `server` として読む（pc・vps は今までどおり・web では使わない）。
- before.json の範囲: 案の操作が触れる日（`rk.plan.op_days`）の ISO 週を全部読む（12 週まで）。日の分からない操作は案の週を読み、画面に注意を出して `warnings` に残す。1 ページに収まらない週は日ごとに読み直し、id で重なりを除く。
- web で書けるのは `/auth/me` の役割が admin のアカウントだけ（apply・undo）。
- basis_hash の案を web で断るときは「SQL が使える所（らく助の画面の右下のエージェント）で案を作り直すか、PO の了承のうえで --no-basis-check」と案内する。
- web の undo.json の戻せない操作の注意は「この PC からはサーバーの控えを取れないため、戻すのは画面の取り消しになります」。
