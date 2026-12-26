"""カイポケを読んで確かめる（読むだけ）。会話の中で、画面の了承と承認番号を取ってから中継が動かす。

読めるのは 2 種類だけ（どちらも画面と同じ API・カイポケのロボットを 1〜2 分動かす）:
  ``diff``            … 送る前の違い（POST /integrations/diff-local）
  ``import-preview``  … 取り込みの下見（POST /integrations/smart-inbound-preview/start → 結果を待つ）

- 了承で固定するもの: 種類・週・月（と、確かめ直す送信のジョブ）。案は ``build_read_plan`` が作ったままの形だけを
  受け付ける（``read_op``）。ほかの操作や文は混ぜられない。
- 書く道（rk.applyrun.apply_plan）は通らない。中継は ``OneReadApi`` で、了承された 1 回の読み取りだけを通す。
- 結果を見せた後の送信・取り込みは、今までどおり別の案と別の了承で。
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from typing import Any

from rk import RkError
from rk.opsbase import Api, Op, register
from rk.ops.kaipoke import (_date, diff_local_request, item_date, items_table, job_status, list_items, months_of_week,
                            now_jst, settle_rows, summarize_items)
from rk.ops.kaipoke_import import build_import_op, summarize_preview, wait_preview

NAME = "kaipoke-read"
READS = {"diff": "送る前の違い", "import-preview": "取り込むと変わるところ"}
_KEYS = {"op", "label", "read", "week_start", "week_end", "month", "job_id"}

_register = register if __name__ != "__main__" else (lambda cls: cls)


@_register
class KaipokeRead(Op):
    """読むだけの案の検査。動かすのは中継だけ（apply_plan は断る）。"""

    name = NAME
    summary = "カイポケを読んで確かめる（読むだけ・らく助もカイポケも変わらない）"
    undoable = True

    def validate(self, op):
        errs = [f"{k} は書けません" for k in sorted(set(op) - _KEYS)]
        if op.get("read") not in READS:
            errs.append(f"read は {' か '.join(READS)}")
        ws, we = _date(op.get("week_start")), _date(op.get("week_end"))
        if ws is None or ws.weekday() != 0 or we != ws + timedelta(days=6):
            errs.append("week_start は月曜日・week_end はその週の日曜日（YYYY-MM-DD）")
        elif op.get("month") != ws.strftime("%Y-%m"):
            errs.append("month は week_start の月（月をまたぐ週も、1 回で両方の月を読む）")
        if op.get("job_id") and op.get("read") != "diff":
            errs.append("job_id を書けるのは diff だけ")
        return errs

    def request(self, op):
        if op["read"] == "diff":
            return diff_local_request(op["month"], op["week_start"], op["week_end"])
        return ("POST", "/integrations/smart-inbound-preview/start", {"weekStart": op["week_start"]})

    def needs_kaipoke(self, op):
        return True

    def execute(self, api, op):
        raise RkError("カイポケを読む案は、反映の道では動かせません")


def build_read_plan(read: str, week_start: str, job_id: str | None = None) -> dict:
    """読むだけの案。文も形もここで決める（人が見る文を、案ごとに書きかえさせない）。"""
    ws = _date(week_start)
    if read not in READS or ws is None or ws.weekday() != 0:
        raise RkError("読む種類（diff か import-preview）と、週の月曜日（YYYY-MM-DD）を指定してください")
    we = ws + timedelta(days=6)
    week = f"{ws.month}/{ws.day}〜{we.month}/{we.day} の週"
    op = {"op": NAME, "label": f"カイポケを読む（{week}）", "read": read, "week_start": ws.isoformat(),
          "week_end": we.isoformat(), "month": ws.strftime("%Y-%m")}
    if job_id:
        op["job_id"] = str(job_id)
    return {"kind": NAME, "title": f"カイポケを読む（{week}）", "target": {"week_start": ws.isoformat()},
            "summary": [f"カイポケを読んで確かめます（{week}）。らく助の予定も、カイポケの予定も変わりません。",
                        f"見るもの: {READS[read]}"],
            "ops": [op], "checks": [], "warnings": []}


def read_op(plan: dict) -> dict | None:
    """読むだけの案なら、その操作。読む操作がほかの操作や決まりと違う文と混ざっていたら断る。無ければ None。"""
    ops = [o for o in plan.get("ops") or [] if isinstance(o, dict)]
    op = next((o for o in ops if o.get("op") == NAME), None)
    if op is None and plan.get("kind") != NAME:
        return None
    if op is None or KaipokeRead().validate(op) or plan != build_read_plan(
            op["read"], op["week_start"], op.get("job_id")):
        raise RkError("カイポケを読む案は、python -m rk.ops.kaipoke_read で作ったまま出してください"
                      "（ほかの操作や文は混ぜられません）")
    return op


class OneReadApi:
    """了承された 1 回の読み取りだけを通す Api。GET は通す。ほかの POST・PUT・PATCH・DELETE と 2 回目は断る。"""

    def __init__(self, api: Api, op: dict):
        self._api = api
        self._left: tuple | None = KaipokeRead().request(op)

    def get(self, path: str, params: dict | None = None) -> Any:
        return self._api.get(path, params)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if self._left is None or (method.upper(), path, body) != self._left:
            raise RkError("カイポケを読む了承では、了承された 1 回の読み取りのほかは何もできません")
        self._left = None
        return self._api.call(method, path, body)


def run_read(api: Api, op: dict) -> dict:
    """読んで、人に見せる要点と、次の案に使う材料を返す（書かない）。"""
    one = OneReadApi(api, op)
    ws = _date(op["week_start"])
    out: dict[str, Any] = {"read": op["read"], "week_start": op["week_start"], "week_end": op["week_end"],
                           "month": op["month"]}
    res = one.call(*KaipokeRead().request(op)) or {}
    if op["read"] == "diff":
        sheet = str(res["sheetId"])
        items = list_items(one, sheet)
        out |= {"sheet_id": sheet, "summary": summarize_items(items, ws), "table": items_table(items, ws)}
        months = months_of_week(ws, _date(op["week_end"]))
        if len(months) > 1:  # 読むのは 1 回。送る案だけを月ごとに分ける（それぞれの item_ids）
            out["send_by_month"] = {m: [str(it["id"]) for it in items if it.get("include")
                                        and (item_date(it, ws) or date.min).strftime("%Y-%m") == m] for m in months}
            other = sum(1 for it in items if it.get("include")) - sum(map(len, out["send_by_month"].values()))
            if other:  # 日付が決まらず、どちらの月でも送れない行（件数だけ。人に確かめてもらう）
                out["send_by_month"]["other"] = other
        if op.get("job_id"):  # 途中で止まった送信を、読み直した中身で決める
            job = job_status(one, op["job_id"]) or {}
            old = str((job.get("params") or {}).get("sheet_id") or "")
            out["rows"] = settle_rows(job, list_items(one, old) if old else [], items, ws)
    else:
        job_id = res.get("jobId") or res.get("job_id")
        if not job_id:
            raise RkError("プレビューを始められませんでした（受付番号がありません）")
        done = wait_preview(one, str(job_id))
        s = summarize_preview(done["preview"])
        out |= {"preview_job_id": done["job_id"], "completed_at": done["completed_at"], "summary": s,
                "table": items_table(list_items(one, s["sheet_id"]), ws) if s["sheet_id"] else [],
                "op": build_import_op(op["week_start"], done, now_jst().isoformat(timespec="seconds"))}
    out["read_at"] = now_jst().isoformat(timespec="seconds")
    return out


# ---------------------------------------------------------------------------
# 小さなコマンド（会話の中だけ）: 読む案を作る → rk plan submit → 画面の了承 → rk apply --approved ap_…
#   PYTHONPATH=. python -m rk.ops.kaipoke_read diff --week-start 2026-10-19 --out plan.json
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    import argparse

    from rk.config import load_config

    ap = argparse.ArgumentParser(prog="python -m rk.ops.kaipoke_read", description="カイポケを読む案を作る（読むだけ）")
    ap.add_argument("read", choices=tuple(READS))
    ap.add_argument("--week-start", required=True, help="月曜日（YYYY-MM-DD）")
    ap.add_argument("--job", help="途中で止まった送信を確かめ直すときのジョブ（diff だけ）")
    ap.add_argument("--out", required=True, help="案（plan.json）を書く先")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    if getattr(load_config(), "mode", None) != "relay":
        raise SystemExit("この案は、らく助の画面の会話の中だけで使います。ここでは rk.ops.kaipoke diff か "
                         "rk.ops.kaipoke_import preview を、了承を取ってから使ってください")
    plan = build_read_plan(a.read, a.week_start, a.job)
    errs = KaipokeRead().validate(plan["ops"][0])
    if errs:
        raise SystemExit("・".join(errs))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    print(f"読む案を作りました: {a.out}\n次に: rk plan submit {a.out}（了承が届くまで読みません）")
    return 0


__all__ = ["KaipokeRead", "OneReadApi", "build_read_plan", "read_op", "run_read"]

if __name__ == "__main__":
    raise SystemExit(main())
