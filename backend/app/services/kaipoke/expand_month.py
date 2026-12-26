"""月の展開：選べる月・結果の整え・1 名ずつの上書きの重ね合わせ。

設計書: ``docs/plans/kaipoke-expand-month-select-design-2026-12-05.md``。

RPA サーバーの ``/api/expand`` (``lib/kaipoke_expand.py``) が返す結果の形::

    {success, skipped, failed, total, details{new, overwritten}, exists, unknown,
     not_attempted, users[{index, name, user_id, status, reason, message,
     rows_before, rows_after}], engine, mode, month, stopped, stop_reason, not_visited}

``users[].status`` は success・overwritten・skipped・exists・failed・unknown・not_attempted。
RPA の道 (engine=rpa) は users に user_id を持たず、status も success・overwritten・
skipped・それ以外 (= 失敗) だけ。

ここは DB に触らない (呼び出し側が ``KaipokeJob`` に入れる)。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from app.services.kaipoke.sync_report_items import stop_reason

# 画面の数の並び (新しく展開・上書き・予定があるので飛ばした・パターンなし・失敗・分からない・送っていない)
EXPAND_STATUSES: tuple[str, ...] = (
    "success",
    "overwritten",
    "exists",
    "skipped",
    "failed",
    "unknown",
    "not_attempted",
)

_USER_KEYS = (
    "index",
    "name",
    "user_id",
    "status",
    "reason",
    "message",
    "rows_before",
    "rows_after",
)
_RESULT_KEYS = (
    "success",
    "skipped",
    "failed",
    "total",
    "details",
    "exists",
    "unknown",
    "not_attempted",
    "engine",
    "mode",
    "month",
    "stopped",
    "stop_reason",
)


def allowed_expand_months(today: date) -> list[str]:
    """展開できる月 ("YYYY-MM")：来月〜いまの月＋3 か月 (PO 12/5)。``today`` は JST の今日。"""
    out: list[str] = []
    for k in range(1, 4):
        idx = today.year * 12 + (today.month - 1) + k
        out.append(f"{idx // 12:04d}-{idx % 12 + 1:02d}")
    return out


def normalize_status(raw: Any) -> str:
    """知らない status (RPA の error など) は failed に寄せる。"""
    s = str(raw or "")
    return s if s in EXPAND_STATUSES else "failed"


def _clean_user(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    out = {k: entry.get(k) for k in _USER_KEYS if entry.get(k) is not None}
    out["status"] = normalize_status(entry.get("status"))
    if out.get("reason") is not None:
        out["reason"] = stop_reason(str(out["reason"]), str(out.get("message") or ""))
    if out.get("user_id") is not None:
        out["user_id"] = str(out["user_id"])
    return out


def trim_expand_result(result: Any) -> dict[str, Any]:
    """RPA の結果からジョブに残すものだけを取る (not_visited は数だけ)。"""
    if not isinstance(result, dict):
        return {}
    out: dict[str, Any] = {k: result[k] for k in _RESULT_KEYS if k in result}
    users = [u for u in (_clean_user(e) for e in result.get("users") or []) if u is not None]
    out["users"] = users
    not_visited = result.get("not_visited")
    if isinstance(not_visited, list):
        out["not_visited_count"] = len(not_visited)
    return out


def count_users(users: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(EXPAND_STATUSES, 0)
    for u in users:
        counts[normalize_status(u.get("status"))] += 1
    return counts


def counts_from_result(result: dict[str, Any]) -> dict[str, int]:
    """users が無い結果 (古い RPA など) は数の欄から数える。"""
    raw_details = result.get("details")
    details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}

    def _n(v: Any) -> int:
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    return {
        "success": _n(details.get("new")),
        "overwritten": _n(details.get("overwritten")),
        "exists": _n(result.get("exists")),
        "skipped": _n(result.get("skipped")),
        "failed": _n(result.get("failed")),
        "unknown": _n(result.get("unknown")),
        "not_attempted": _n(result.get("not_attempted")),
    }


def merge_followups(
    users: list[dict[str, Any]], followups: list[list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """月全体の一覧に、後から 1 名ずつ上書きした結果を ``user_id`` で重ねる。

    ``followups`` は古い順。一覧に無い方 (月全体の後で足した方など) は末尾に足す。
    """
    merged = [dict(u) for u in users]
    pos = {u["user_id"]: i for i, u in enumerate(merged) if u.get("user_id")}
    for entries in followups:
        for e in entries:
            uid = e.get("user_id")
            if not uid:
                continue
            if uid in pos:
                base = merged[pos[uid]]
                merged[pos[uid]] = {
                    **e,
                    "index": base.get("index"),
                    "name": e.get("name") or base.get("name"),
                }
            else:
                pos[uid] = len(merged)
                merged.append(dict(e))
    return merged
