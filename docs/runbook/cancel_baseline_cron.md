# 元の予定の控え (キャンセル率の基準) cron 設定手順

設計: `docs/plans/staff-cancel-rate-design-2026-12-10.md` §2。

週の元の予定は、ふだんはその週の「週のお知らせ」(SMS) を本番の窓口で最初に送った時点で
らく助が自動で控える (cron は要らない)。控えに失敗したときは、その週の次の本番の送信で
もう一度控え、管理者へベル (「〇/〇 の週の元の予定を控えられませんでした」・週に 1 回だけ) を出す。
控えの無いまま週が始まったときは、月曜 0:00 (日本時間) にこの cron が控える。

`sms_jobs_cron.md` と同じ「VPS 側 cron + 管理 API (admin Bearer token)」方式。トークン・
ユーザー・秘密のファイルも同じものを使う (`carelink-cron` user・
`/home/carelink-cron/.secrets/carelink.env` の `ADMIN_TOKEN`)。

| ジョブ | エンドポイント | 時刻 (cron は UTC) |
|---|---|---|
| 控えの無いまま始まった週を控える | `POST /api/v1/dashboard/cancel-baseline/monday/run` | 月曜 00:01 JST = 日曜 15:01 UTC |

置き場所は dashboard のまま (SMS の cron の口 `/api/v1/sms/.../run` は SMS の旗が OFF だと
動かないため使わない。admin の cron の口は機能ごとに別のルーターで、合うものが無い)。

- その週の控えがすでにあれば何もしない (`{"skipped":"exists"}`)。何回流しても同じ週に 2 つは作らない。
- `week_start` を付けないときは、日本時間の月曜 (何時でも) にだけその週を控える。
  月曜でなければ何もしない (`{"skipped":"not_monday"}`)。前の週を後から控えないため。
- 控えの種類: その週を本番の窓口で送った記録が無ければ `no_sms_monday`、送った記録が
  あるのに控えが無ければ `sms_send_missed` (送信のときの控えが失敗したまま)。
- 控えの仕組みを入れる前に送った週 (12/14 の週まで・`LEGACY_LAST_WEEK`) で本番の送信の
  記録があれば何もしない (`{"skipped":"sent_without_baseline"}`)。この週は下の CSV から埋める。
- 作ったときは `{"created":true,"week_start":"YYYY-MM-DD","trigger_kind":"...","visits":N}`。
  控えの時刻は流した時刻。
- 同時に流しても 2 つは作らない (後の方は `{"skipped":"exists"}`)。書き込みの違反で、確かめ直しても
  控えが無いときは `{"error":"integrity_error","week_start":"..."}` を返す (log を見る)。
- SMS の旗 (`sms_notify`) が OFF でも動く。

## VPS 側 cron 設定 (初回のみ)

```bash
sudo -u carelink-cron crontab -e
```

以下 1 行を足す (今ある行はそのまま残す):

```cron
# 元の予定の控え: お知らせを送らなかった週を月曜 00:01 JST (= 日曜 15:01 UTC) に控える
1 15 * * 0  set -a; . /home/carelink-cron/.secrets/carelink.env; set +a; curl -sS -m 120 -X POST -H "Authorization: Bearer ${ADMIN_TOKEN}" -H "Content-Type: application/json" https://carelink.kaipoke-api.net/api/v1/dashboard/cancel-baseline/monday/run >> /home/carelink-cron/cancel_baseline.log 2>&1
```

### cron を逃した週を後から控える

月曜に cron が動かなかったときは、その週の月曜を `week_start` に付けて流す
(月曜の日付で、12/21 の週から、いまの週まで。違うと 422。12/14 の週までを、いまの
実績に近い予定で控えないため)。控えの時刻は流した時刻になる。

```bash
sudo -u carelink-cron bash -c 'set -a; . /home/carelink-cron/.secrets/carelink.env; set +a; curl -sS -X POST -H "Authorization: Bearer ${ADMIN_TOKEN}" "https://carelink.kaipoke-api.net/api/v1/dashboard/cancel-baseline/monday/run?week_start=2026-12-21"'
```

### 初回の手動確認

月曜以外に流すと `{"skipped":"not_monday",...}` が返る (正常・何も書かない)。

```bash
sudo -u carelink-cron bash -c 'set -a; . /home/carelink-cron/.secrets/carelink.env; set +a; curl -sS -X POST -H "Authorization: Bearer ${ADMIN_TOKEN}" https://carelink.kaipoke-api.net/api/v1/dashboard/cancel-baseline/monday/run'
```

## 過去の週を CSV の控えから埋める (一回限り)

12/14 の週は、お知らせ (12/9 11:51 JST) の 2 分前に取り込んだカイポケの予定の CSV の控え
(`kaipoke_csv_snapshots`) から埋める。既定は dry-run (件数だけを出す・お名前は出さない)。

```bash
docker exec carelink-backend python scripts/backfill_week_baseline_from_csv.py \
  --week-start 2026-12-14 --before 2026-12-09T11:51:00+09:00
# 出てきた控えの id・取った時刻・行数を確かめてから
docker exec carelink-backend python scripts/backfill_week_baseline_from_csv.py \
  --week-start 2026-12-14 --snapshot-id <上の id> --apply
```

その週の控えがすでにあれば書かない (先に dry-run で `already_exists` を確かめる)。

- `--snapshot-id` の控えは、その週の週の控えか、その週の日を含む月の控えでなければ止まる
  (`snapshot_week_mismatch`・`snapshot_month_mismatch`)。
- CSV の日付の欄は「日」だけ。月の控えはその月の日として読み、週の外の日の行は捨てる。
  月をまたぐ週を月の控え 1 つから読むと、もう片方の月の日は入らない (`partial_week` と注意が出る)。
12/14 の週は本番ですでに送ってあるので、送り直しや月曜の手当てでは控えが作られない。
CSV から埋めるまで、その週の控えは無いままになる。

## キャンセル見込みの抜き出し (段階 2・毎日)

設計 §3・API `docs/plans/staff-cancel-rate-api-2026-12-11.md`。週が終わった控えの週
(いまの週から 6 週前まで) について、元の予定と行った証拠 (QR・らく助の完了・カイポケの
実績の控え) を比べて、キャンセル見込みを作る・見直す。毎日流す (週の翌日に仮の一覧が出て、
月の初めにカイポケの実績を読んだ後の回で確定に変わる)。

| ジョブ | エンドポイント | 時刻 (cron は UTC) |
|---|---|---|
| キャンセル見込みを抜き出す・見直す | `POST /api/v1/dashboard/cancel-candidates/extract/run` | 毎日 00:20 JST = 15:20 UTC |

- 何回流しても同じ (訪問 1 件に見込み 1 行)。人の判定・メモ・数える職員は変えない。
- カイポケは読まない (すでに控えてある実績の CSV だけを使う)。
- 返り値: `{"weeks":[{"week_start":"YYYY-MM-DD","candidates":N,"transfers":N,"resolved":N,"created":N,...}]}`。

以下 1 行を足す (今ある行はそのまま残す):

```cron
# キャンセル見込み: 毎日 00:20 JST (= 15:20 UTC) に抜き出す・見直す
20 15 * * *  set -a; . /home/carelink-cron/.secrets/carelink.env; set +a; curl -sS -m 300 -X POST -H "Authorization: Bearer ${ADMIN_TOKEN}" -H "Content-Type: application/json" https://carelink.kaipoke-api.net/api/v1/dashboard/cancel-candidates/extract/run >> /home/carelink-cron/cancel_candidates.log 2>&1
```

1 つの週だけを見直すとき (終わった週の月曜・控えがある週。違うと 422):

```bash
sudo -u carelink-cron bash -c 'set -a; . /home/carelink-cron/.secrets/carelink.env; set +a; curl -sS -X POST -H "Authorization: Bearer ${ADMIN_TOKEN}" "https://carelink.kaipoke-api.net/api/v1/dashboard/cancel-candidates/extract/run?week_start=2026-12-21"'
```
