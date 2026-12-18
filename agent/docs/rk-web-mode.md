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

ログインの決まりは pc と同じです。トークンは `~/.rakusuke/token.json` に保存し、使い回します。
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
| `rk journal`・`rk progress` | `source.basis_hash` のある案の `rk apply`（作った後の変化を SQL で確かめるため。PO の了承のうえで `--no-basis-check`） |

断るときの言葉は「この PC では集計の SQL は使えません。画面と同じ読み口（rk get）で答えるか、らく助の画面の右下のエージェントに頼んでください。」です。
最新のカイポケは読めません。らく助にある最後の写しだけが読めます。カイポケから取り直すときは、画面の右下のエージェントに頼みます。

## 書き込みの守り

手順は pc と同じで、`rk backup` → `rk apply` → `rk verify` の順です。

- `rk backup --label <名前>` は、サーバーの控え（pg_dump）を取れません。そのことを知らせ、`runs/backups.jsonl` に印（`kind: web`）だけを残します。
- `rk apply`・`rk undo` は、`--approved "<誰が・いつ>"` と 30 分以内の web の印が無いと動きません。
- web の印は pc・vps の反映では使えません。pc・vps で取った控えの記録も、web の反映では使えません。
- `--backup` は web では使えません。
- 反映の前に、案の週（月〜日）の訪問を画面と同じ読み口で読み、`runs/<実行>/before.json` に残します。読めなければ書きません。
- 実行の記録（`meta.json`）に `mode: web` と、ログインした人（ID・名前・役割だけ）を残します。

**サーバー側の控えはありません。** 戻すときは `rk undo <実行>`（了承が要る）か、らく助の画面で合わせます。
画面から戻せない操作（週を型から作るなど）は、この PC からは戻す手段がありません。案の時点で必ず伝えます。
