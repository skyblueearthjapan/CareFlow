# rk を事業所の PC で使う（RK_MODE=web）

事業所の管理者が、自分の PC の Claude から rk を使うための手引きです。
本人のらく助のアカウントで、画面と同じ入口（`https://carelink.kaipoke-api.net/api/v1`）だけを使います。
SSH もサーバーの鍵も使いません。設計は `../../docs/plans/rk-web-mode-design-2026-12-18.md` です。

## 用意すること

1. `agent/` を PC に置きます（`agent/rk`・`AGENTS.md`・`PERSONA.md`・`.claude/skills`）。Python が要ります（標準ライブラリだけで動きます）。
2. 本人の ID とパスワードを `~/.rakusuke/credentials.json` に書きます。リポジトリの中には置きません。

   ```json
   {"identifier": "職員コードかメール", "password": "パスワード"}
   ```

   環境変数 `RK_IDENTIFIER`・`RK_PASSWORD` でも渡せます。
3. つなぎ方を web にします。

   ```powershell
   $env:RK_MODE = 'web'
   $env:PYTHONPATH = '.'
   python -m rk whoami
   ```

   別の入口を使うときだけ `RK_BASE_URL` を設定します。`https://` で始まる、ふつうのホスト名だけを受け付けます。
   http・IP アドレス・`user@`・ポート・`?`・`#`・空白は断ります。
   ホストは `carelink.kaipoke-api.net` だけを通します。似た名前（`carelink.kaipoke-api.net.attacker.example` など）も断ります。
   試験の入口など別のホストを使うときは、`~/.rakusuke/web-hosts.json` にホスト名を書きます（環境変数だけでは足せません）。このファイルと `credentials.json` は人が書きます。AI に書かせたり、読ませたりしないでください。

   ```json
   {"hosts": ["stg.example.net"]}
   ```

ログインの決まりは pc と同じです。トークンは `~/.rakusuke/token.json` に保存し、使い回します。
トークンには入口（`origin`）を書き、入口が違うトークンは使いません（ログインし直します）。
pc・vps で取った古い `token.json`（`origin` が無いもの）は、web では使いません。
入口が転送（HTTP 30x）を返したときは、転送先へは行かずに止めます（ログインの情報を外へ送らないため）。
ログインは 15 分に 3 回までに抑えます（らく助は 15 分に 5 回で締め出すため）。
パスワードとトークンは画面にも記録にも出しません。

## 使えるコマンドと、断るコマンド

| 使える | 断る（または、つながずに使うときだけ） |
|---|---|
| `rk whoami`・`rk get`・`rk post-read` | `rk sql`（名前つき・`--file`・`--list` のすべて） |
| `rk plan check`・`resolve`・`report` | `rk period scope`（件数を SQL で読むため） |
| `rk backup`（印だけ。下を参照） | `rk level week`・`day`（`--from-dir` と手元の設定があるときだけ動く） |
| `rk apply`・`rk verify`・`rk undo` | `rk courseplan`（`--from-raw` のときだけ動く） |
| `rk week preview-clear`・`preview-generate` | `rk template new`・`commit`（マスターを SQL で読むため。`commit --no-master-check` は案が `ready:false` になる） |
| `rk template draft-*`（画面の下書き）・`solve`・`whatif`・`move`・`compare`・`report`・`list` | `rk plan submit`（中継の中だけ。今までと同じ） |
| `rk journal`・`rk progress` | `source.basis_hash` のある案の `rk apply`（作った後の変化を SQL で確かめるため。SQL が使える所（らく助の画面の右下のエージェント）で案を作り直すか、PO の了承のうえで `--no-basis-check`） |

断るときの言葉は「この PC では集計の SQL は使えません。画面と同じ読み口（rk get）で答えるか、らく助の画面の右下のエージェントに頼んでください。」です。
最新のカイポケは読めません。らく助にある最後の写しだけが読めます。カイポケから取り直すときは、画面の右下のエージェントに頼みます。

## カイポケの確認画面

カイポケの確認画面（人であることの確認）には触らないでください。
`rk` はこの確認の口を断ります。ブラウザの操作や直接の通信でも通さないでください。
通すのは、らく助の画面を開いている管理者本人だけです。

連携が止まっていると、`rk` は `human_check_needed` を JSON で出し、終了コード 3 で終わります。カイポケには行きません。試し直さず、次のように知らせて待ちます。

| `can_assist` | 知らせること |
|---|---|
| true | カイポケ連携の画面の［確認を通してつなぐ］から、ご自身で通してください |
| false（ボタンが出ていない） | 連携は止まっています。急ぐ予定は、保存した CSV から取り込めます |

この PC の会話にはカードが出ません。つながったと聞いたら、`python -m rk.ops.kaipoke state` で確かめてから続けます。
送っている途中で止まったときは、同じシートを送り直さないでください。`recheck --plan <plan.json> --job <ジョブ> --approved "<誰が・いつ>"` で読み直し、残りは新しい案と新しい了承で送ります。

## 書き込みの守り

手順は pc と同じで、`rk backup` → `rk apply` → `rk verify` の順です。

- `rk backup --label <名前>` は、サーバーの控え（pg_dump）を取れません。そのことを知らせ、`runs/backups.jsonl` に印（`kind: web`）だけを残します。
- `rk apply`・`rk undo` は、`--approved "<誰が・いつ>"` と 30 分以内の web の印が無いと動きません。
- web の印は pc・vps の反映では使えません。pc・vps で取った控えの記録も、web の反映では使えません。
- `--backup` は web では使えません。
- web で書けるのは、らく助の管理者のアカウント（`/auth/me` の役割が admin）だけです。ほかの役割では `rk apply`・`rk undo` を断ります。
- 反映の前に、案の操作が触れる日の週（ISO 週ごと・月〜日）の訪問を画面と同じ読み口で読み、`runs/<実行>/before.json` に残します。読めなければ書きません。
  - 触れる日は、操作の日付・曜日＋週・`date_from`〜`date_to` から求めます。触れる週は 12 週までです。
  - 日の分からない操作（マスターの変更など）があるときは、案の週を読み、「注意: 日の分からない操作が…」と画面に出し、`before.json` の `warnings` に残します。
  - 1 ページ（500 件）に収まらない週は日ごとに読み直し、同じ訪問の重なりは除きます。件数が合わないときは `warnings` に残します。
- 実行の記録（`meta.json`）に `mode: web` と、ログインした人（ID・名前・役割だけ）を残します。

**サーバー側の控えはありません。** 戻すときは `rk undo <実行>`（了承が要る）か、らく助の画面で合わせます。
画面から戻せない操作（週を型から作るなど）は、この PC からは戻す手段がありません。案の時点で必ず伝えます。
元に戻す案（`undo.json`）にも「この PC からはサーバーの控えを取れないため、戻すのは画面の取り消しになります」と書きます。
