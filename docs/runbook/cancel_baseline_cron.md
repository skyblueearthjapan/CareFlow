# 元の予定の控え (キャンセル率の基準) cron 設定手順

設計: `docs/plans/staff-cancel-rate-design-2026-12-10.md` §2。

週の元の予定は、ふだんはその週の「週のお知らせ」(SMS) を本番の窓口で最初に送った時点で
らく助が自動で控える (cron は要らない)。お知らせを送らないまま週が始まったときだけ、
月曜 0:00 (日本時間) にこの cron が控える。

`sms_jobs_cron.md` と同じ「VPS 側 cron + 管理 API (admin Bearer token)」方式。トークン・
ユーザー・秘密のファイルも同じものを使う (`carelink-cron` user・
`/home/carelink-cron/.secrets/carelink.env` の `ADMIN_TOKEN`)。

| ジョブ | エンドポイント | 時刻 (cron は UTC) |
|---|---|---|
| お知らせを送らなかった週を控える | `POST /api/v1/dashboard/cancel-baseline/monday/run` | 月曜 00:01 JST = 日曜 15:01 UTC |

- その週の控えがすでにあれば何もしない (`{"skipped":"exists"}`)。何回流しても同じ週に 2 つは作らない。
- 日本時間の月曜でなければ何もしない (`{"skipped":"not_monday"}`)。前の週を後から控えないため。
- 控えが無くても、その週のお知らせを本番ですでに送っていた (控えの仕組みを入れる前に送った
  12/7・12/14 の週など) なら何もしない (`{"skipped":"sent_without_baseline"}`)。
  「お知らせなし」と取り違えないため。この週は下の CSV から埋める。
- 作ったときは `{"created":true,"week_start":"YYYY-MM-DD","visits":N}`。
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
12/14 の週は本番ですでに送ってあるので、送り直しや月曜の手当てでは控えが作られない。
CSV から埋めるまで、その週の控えは無いままになる。
