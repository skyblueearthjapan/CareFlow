"""月をまとめてカイポケへ送る (連携の画面の 2「月の予定を送る」・段階 2).

正典: ``docs/plans/renkei-page-redesign-design-2026-12-05.md`` §15。

* 1 回 = ``kaipoke_month_sends`` の 1 行。週ごとの状態・件数・失敗の行は ``weeks`` に持つ。
* 中は、今の口の関数 (``diff-local`` → ``apply(month=選んだ月)``) を週ごとに順に呼ぶ。
  送る決まり (今日と過ぎた日・担当なし・自動で送れない種類・月の境をまたぐ日付の変更) は
  今の ``apply`` のものがそのまま効く。行ごとの結果は ``kaipoke_job_items`` が正。
* 週は「選んだ月に重なる月曜」のうち、明日以降で選んだ月の日が 1 日でもある週だけ。
* 409 (塞がっている・送信済みのシート) は 1 回だけ待って読み直してから送る。それでも 409 なら
  その週を「送れなかった」にして次の週へ。
* 一度に 1 本 (予約中・送っている途中があれば 409)。
* ［止める］は ``stop_requested`` の印。見張りが次に見たときに、いま送っている週の送信も止める。
* 今夜 22 時の予約は ``scheduled_at``。月の実績の cron (``/monthly-actual/scheduled/run``) が
  ``run_due`` を呼んで始める。
* 試験は ``Steps`` を差し替えて、カイポケを呼ばずに順番・409・止める・数え方を確かめる。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.db.session import get_session_factory
from app.models.kaipoke_job import KaipokeJob, KaipokeJobItem
from app.models.kaipoke_month_send import KaipokeMonthSend
from app.models.user import User
from app.models.visit import Visit
from app.services.kaipoke.human_check import HumanCheckState, read_human_check
from app.services.kaipoke.send_check import INCOMPLETE_REASON, empty_send_check
from app.services.kaipoke_client import (
    HUMAN_CHECK_CODE,
    HUMAN_CHECK_MESSAGE,
    KaipokeHumanCheckError,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.kaipoke_client import KaipokeClient

logger = logging.getLogger(__name__)

JST: Final = ZoneInfo("Asia/Tokyo")

#: 送っている週の見張りの間隔 (秒)。試験で小さくする。
POLL_SECONDS: float = 10.0
#: カイポケが空くのを待つ間隔 (秒) と回数。
IDLE_WAIT_SECONDS: float = 30.0
IDLE_WAIT_TRIES: int = 10
#: 409 のあと、読み直す前に待つ秒数。
CONFLICT_WAIT_SECONDS: float = 30.0
#: 1 週の送信を待つ上限 (分)。
WEEK_DEADLINE_MINUTES: Final = 120
#: 見張りがこれより長く止まっていたら「途中で止まりました」にする (分)。
STALE_MINUTES: Final = 20
#: 予約の時刻からこれより遅れても始められなければ取り下げる。
SCHEDULE_GIVE_UP: Final = timedelta(hours=3)
#: 週ごとに持つ失敗の行の上限。
FAILURE_ROWS_MAX: Final = 50

ACTIVE_STATES: Final = ("scheduled", "running")
_ACTIVE_JOB: Final = ("pending", "running")

#: 「一度に 1 本」を確かめて作るまでを 1 本ずつにする鍵 (PG の advisory lock のキー)。
_START_LOCK_KEY: Final = 7_202_612_050_112
_START_LOCK = asyncio.Lock()

#: 週の状態。
W_WAITING: Final = "waiting"
W_READING: Final = "reading"
W_SENDING: Final = "sending"
W_DONE: Final = "done"
W_FAILED: Final = "failed"
W_STOPPED: Final = "stopped"
W_NOT_SENT: Final = "not_sent"

#: 失敗・結果不明の行の理由 (画面にそのまま出す・機械の言葉を出さない)。
_PLAIN_REASONS: Final = {
    "user_not_found": "カイポケに利用者様が見つかりません（名前の書き方の違いなど）",
    "entry_not_found": "カイポケに、変える前の予定が見つかりません",
    "add_failed_nothing_deleted": "追加できませんでした（前の予定はそのままです）",
    "job_division_unset": (
        "担当の職種が分かりません（何も変えていません。職員の登録で職種を確かめてください）"
    ),
    "job_division_mismatch": (
        "担当の職種が、らく助とカイポケで違います"
        "（何も変えていません。両方の職員の登録を確かめてください）"
    ),
    "staff_not_found": (
        "カイポケの職員の一覧に、担当が見つかりません（職員の登録や名前の書き方を確かめてください）"
    ),
    "old_row_remains_duplicate": "追加はできましたが、前の予定が残っています（カイポケで消してください）",
    "add_failed_rolled_back": "追加できず、前の予定に戻しました",
    "rolled_back_without_staff": (
        "追加できず、前の予定に戻しましたが、担当が空です（カイポケで担当を入れてください）"
    ),
    "grade_change_rollback": "追加できず、前の予定に戻しました",
    "add_failed_row_lost": "追加できず、前の予定も消えました（カイポケで入れてください）",
    "add_failed_old_row_intact": "追加できませんでした（前の予定はそのままです）",
    "human_check": "カイポケの確認画面が出たため、送っていません",
    "login_lost": "カイポケとのつながりが切れたため、送っていません",
    "not_attempted_page_broken": "通信や画面の失敗が続いたため、送っていません",
    "not_attempted_after_unknown": "前の行が書けたか分からないため、送っていません",
    "invalid_date_from": "変える前の日付が読めませんでした",
    "no_rpa_result": "結果が返ってきませんでした（カイポケの画面で確かめてください）",
    "stopped": "止めたときに送っていました（カイポケの画面で確かめてください）",
}
_FAILED_DEFAULT: Final = "カイポケに書けませんでした"
_UNKNOWN_DEFAULT: Final = "書けたか分からない（カイポケの画面で確かめてください）"
#: 送らなかった行の理由 (今日と過ぎた日は数えるだけ)。
EXCLUDED_LABELS: Final = {
    "unassigned": "担当が決まっていない予定",
    "rpa_unsupported": "自動で送れない種類の予定（カイポケで手で入れます）",
    "month_boundary": "月をまたいで日付を変えた予定（カイポケで手で合わせます）",
    "staff_qualification_missing": "担当の資格が未登録の予定",
    "staff_qualification_ambiguous": "同じ名前の職員で資格が食い違う予定",
    "patient_insurance_missing": "患者様の保険が未登録の予定",
    "patient_office_missing": "患者様の主担当拠点が未登録の予定",
    "visit_time_invalid": "開始と終了の時刻が逆か同じ予定",
}

MSG_BUSY: Final = "カイポケのほかの送信・取り込みが動いていたため、送れませんでした"
MSG_STALE: Final = (
    "途中で止まりました（らく助が再起動したためと思われます）。"
    "失敗した週だけもう一度送るか、まとめて送り直してください"
)
#: 思わぬ失敗で止まったとき (中身はログにだけ書く・画面には出さない)。
MSG_CRASH: Final = (
    "途中で止まりました（らく助の中で思わぬ失敗がありました）。"
    "失敗した週だけもう一度送るか、まとめて送り直してください"
)
#: まとめて送っている間に、週ごとの送信・月の実績の送信を押したとき (409)。
MSG_SENDING_GUARD: Final = (
    "いま月の予定をまとめてカイポケへ送っています。終わるか、カイポケ連携の画面で"
    "［止める］を押してから、もう一度押してください"
)
_ERR_READING: Final = "読み直している途中で止まりました"
_ERR_SENDING: Final = "送っている途中で止まりました（カイポケの画面で確かめてください）"

#: 月をまとめて送る本体の中で呼んだ ``apply`` か (本体だけは下の止めを通す)。
_IN_RUNNER: ContextVar[bool] = ContextVar("kaipoke_month_send_runner", default=False)
MSG_TIMEOUT: Final = (
    f"{WEEK_DEADLINE_MINUTES} 分たっても送り終わらなかったため、見張りをやめました"
    "（カイポケの画面で確かめてください）"
)


#: 始める鍵を 10 秒待っても取れなかったとき (409)。
MSG_LOCK_BUSY: Final = "ほかの送信を始めています。少し待ってからもう一度押してください"


class MonthSendError(RuntimeError):
    """API がそのまま返す失敗 (状態コードと日本語の理由)。"""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class StepConflictError(RuntimeError):
    """カイポケが塞がっている・送信済みのシート (409)。読み直してもう 1 回だけ試す。"""


class StepFailedError(RuntimeError):
    """その週は送れなかった (理由は画面にそのまま出す)。"""


class StepNothingError(RuntimeError):
    """その週に送る行が無かった。``attention`` = 送れない違いが残っている。"""

    def __init__(self, note: str, *, attention: bool = False) -> None:
        super().__init__(note)
        self.note = note
        self.attention = attention


# --- 日付と週 ---------------------------------------------------------------------------


def jst_today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(JST).date()


def month_bounds(month: str) -> tuple[date, date]:
    y, m = int(month[:4]), int(month[5:7])
    first = date(y, m, 1)
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def _ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def weeks_of_month(month: str, today: date) -> list[dict[str, Any]]:
    """選んだ月に重なる週のうち、明日以降でその月の日がある週 (送る日の範囲つき)。"""
    first, last = month_bounds(month)
    start = max(first, today + timedelta(days=1))
    out: list[dict[str, Any]] = []
    monday = first - timedelta(days=first.weekday())
    while monday <= last:
        sunday = monday + timedelta(days=6)
        lo, hi = max(monday, start), min(sunday, last)
        if lo <= hi:
            out.append(week_entry(monday, lo, hi, crosses=_ym(monday) != _ym(sunday)))
        monday += timedelta(days=7)
    return out


def week_entry(monday: date, lo: date, hi: date, *, crosses: bool) -> dict[str, Any]:
    """``weeks`` の 1 週。"""
    return {
        "week_start": monday.isoformat(),
        "date_from": lo.isoformat(),
        "date_to": hi.isoformat(),
        "crosses_month": crosses,
        "state": W_WAITING,
        "sheet_id": None,
        "apply_job_id": None,
        "processed": None,
        "total": None,
        "counts": None,
        "excluded": {},
        "failures": [],
        "note": None,
        "attention": False,
        "error": None,
        "retried": False,
    }


def next_tonight(now: datetime | None = None) -> datetime:
    """次の 22:00 (JST)。月の実績の予約と同じ時刻 (``next_default_schedule``)。"""
    from app.services.monthly_actual.service import next_default_schedule

    return next_default_schedule(now)


def selectable_months(today: date) -> list[str]:
    """送れる月: いまの月〜いまの月＋3 か月 (画面の月の欄と同じ)。"""
    base = today.year * 12 + today.month - 1
    return [f"{(base + i) // 12:04d}-{(base + i) % 12 + 1:02d}" for i in range(4)]


# --- 読み出しと形 -----------------------------------------------------------------------


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _iso(value: datetime | None) -> str | None:
    v = _aware(value)
    return v.isoformat() if v is not None else None


def totals(weeks: list[dict[str, Any]]) -> dict[str, int]:
    """週を足した件数 (送った・失敗・結果不明・送らなかった・週の失敗)。"""
    out = {"sent": 0, "failed": 0, "unknown": 0, "excluded": 0, "planned": 0, "processed": 0}
    out["week_errors"] = 0
    for w in weeks:
        c = w.get("counts") or {}
        for k in ("sent", "failed", "unknown", "excluded"):
            out[k] += int(c.get(k) or 0)
        out["planned"] += int(w.get("total") or 0)
        out["processed"] += int(w.get("processed") or 0)
        if w.get("error"):
            out["week_errors"] += 1
    return out


def retry_weeks(run: KaipokeMonthSend) -> list[str]:
    """［失敗した週だけもう一度送る］で送る週。結果不明の行がある週は入れない (二重の行を防ぐ)。"""
    if run.state in ACTIVE_STATES:
        return []
    out: list[str] = []
    for w in run.weeks or []:
        c = w.get("counts") or {}
        if int(c.get("unknown") or 0) > 0 or w.get("unknown_possible"):
            continue
        failed_rows = int(c.get("failed") or 0) > 0
        broken = bool(w.get("error"))
        # 途中で止まった (再起動・時間切れ) 1 回は、送っていない週も送り直す。
        # ［止める］で止めた 1 回の送っていない週は入れない (止めたのは人の判断)。
        interrupted = run.state == "failed" and w.get("state") == W_NOT_SENT
        if failed_rows or broken or interrupted:
            out.append(str(w["week_start"]))
    return out


def run_view(run: KaipokeMonthSend, *, by_name: str | None = None) -> dict[str, Any]:
    weeks = list(run.weeks or [])
    return {
        "id": str(run.id),
        "month": run.month,
        "state": run.state,
        "mode": run.mode,
        "scheduled_at": _iso(run.scheduled_at),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "stop_requested": bool(run.stop_requested),
        "retry_of": str(run.retry_of) if run.retry_of else None,
        "error": run.error,
        "weeks": weeks,
        "totals": totals(weeks),
        "retry_weeks": retry_weeks(run),
        "created_by": by_name,
    }


async def _by_name(db: AsyncSession, run: KaipokeMonthSend | None) -> str | None:
    if run is None or run.created_by_user_id is None:
        return None
    user = await db.get(User, run.created_by_user_id)
    if user is None:
        return None
    from app.services.kaipoke.sync_report_items import executor_name

    return executor_name(user)


async def active_run(db: AsyncSession) -> KaipokeMonthSend | None:
    return await db.scalar(
        select(KaipokeMonthSend)
        .where(KaipokeMonthSend.state.in_(ACTIVE_STATES))
        .order_by(KaipokeMonthSend.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def latest_run(db: AsyncSession, month: str) -> KaipokeMonthSend | None:
    """その月の、送り始めた最後の 1 回 (予約のまま取り消した・取り下げた 1 回は入れない)。"""
    return await db.scalar(
        select(KaipokeMonthSend)
        .where(KaipokeMonthSend.month == month, KaipokeMonthSend.started_at.is_not(None))
        .order_by(KaipokeMonthSend.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def last_schedule_end(
    db: AsyncSession, month: str, after: KaipokeMonthSend | None
) -> KaipokeMonthSend | None:
    """その月の、送り始める前に終わった最後の予約 (取り消し・取り下げ)。``after`` より新しいときだけ。"""
    stmt = select(KaipokeMonthSend).where(
        KaipokeMonthSend.month == month,
        KaipokeMonthSend.started_at.is_(None),
        KaipokeMonthSend.state.not_in(ACTIVE_STATES),
    )
    ended = await db.scalar(stmt.order_by(KaipokeMonthSend.created_at.desc()).limit(1))
    if ended is None or after is None:
        return ended
    # 時刻の比べは Python で (SQLite の文字の時刻を SQL で比べると、同じ秒で外れるため)。
    a, b = _aware(ended.created_at), _aware(after.created_at)
    return ended if a is not None and b is not None and a >= b else None


async def running_run_id(db: AsyncSession) -> uuid.UUID | None:
    return await db.scalar(
        select(KaipokeMonthSend.id).where(KaipokeMonthSend.state == "running").limit(1)
    )


async def ensure_not_sending(db: AsyncSession) -> None:
    """まとめて送っている途中なら 409 (週ごとの送信・月の実績の送信を割り込ませない)。

    週と週の合間はカイポケが空いて見えるため、カイポケの状態だけでは止められない。
    まとめて送る本体が中で呼ぶ ``apply`` だけは通す (``_IN_RUNNER``)。
    """
    if _IN_RUNNER.get():
        return
    await settle_stale(db)
    # 「始める」と同じ鍵を取り、呼び出し側がジョブを作って commit するまで持つ
    # (確かめた後・ジョブを作る前に、まとめて送るが始まる隙間を閉じる)。
    await _take_start_lock(db)
    if await running_run_id(db) is not None:
        await db.rollback()
        raise MonthSendError(409, MSG_SENDING_GUARD)


async def _take_start_lock(db: AsyncSession) -> None:
    """PG の advisory lock (トランザクションの終わりまで)。SQLite (試験) では何もしない。

    待つのは ``lock_timeout`` まで (10 秒)。待ちきれなければ 409 (押した人にもう一度押してもらう)。
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    try:
        await db.execute(text("SET LOCAL lock_timeout = '10s'"))
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _START_LOCK_KEY})
    except DBAPIError as exc:
        if not _is_lock_timeout(exc):
            raise
        await db.rollback()
        raise MonthSendError(409, MSG_LOCK_BUSY) from exc


def _is_lock_timeout(exc: DBAPIError) -> bool:
    """``lock_timeout`` で待ちきれなかったか (SQLSTATE 55P03 lock_not_available)。"""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code == "55P03"


def _close_interrupted(weeks: list[dict[str, Any]]) -> None:
    """読み直し・送っている途中で止まった週を閉じる (送っている途中は結果が分からない)。"""
    for w in weeks:
        if w["state"] == W_READING:
            w.update(state=W_FAILED, error=_ERR_READING)
        elif w["state"] == W_SENDING:
            w.update(state=W_FAILED, error=_ERR_SENDING, unknown_possible=True)


async def settle_stale(db: AsyncSession, now: datetime | None = None) -> None:
    """見張りが止まった (再起動など) 1 回を「途中で止まりました」にする (commit する)。"""
    current = now or datetime.now(UTC)
    run = await active_run(db)
    if run is None or run.state != "running":
        return
    beat = _aware(run.heartbeat_at) or _aware(run.started_at)
    if beat is None or current - beat < timedelta(minutes=STALE_MINUTES):
        return
    weeks = [dict(w) for w in run.weeks or []]
    for w in weeks:
        if w["state"] == W_WAITING:
            w["state"] = W_NOT_SENT
    _close_interrupted(weeks)
    await db.execute(
        update(KaipokeMonthSend)
        .where(KaipokeMonthSend.id == run.id, KaipokeMonthSend.state == "running")
        .values(state="failed", finished_at=current, error=MSG_STALE, weeks=weeks)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def changed_after(db: AsyncSession, month: str, since: datetime, today: date) -> bool:
    """その月の明日以降の訪問を ``since`` の後に変えたか (取消・削除も更新時刻が変わる)。"""
    first, last = month_bounds(month)
    lo = max(first, today + timedelta(days=1))
    if lo > last:
        return False
    latest = await db.scalar(
        select(func.max(Visit.updated_at)).where(Visit.visit_date >= lo, Visit.visit_date <= last)
    )
    latest = _aware(latest)
    return latest is not None and latest > (_aware(since) or since)


async def _chain(db: AsyncSession, run: KaipokeMonthSend) -> list[KaipokeMonthSend]:
    """``run`` から ``retry_of`` をたどった 1 回の並び (新しい順・最後がはじめの 1 回)。"""
    out = [run]
    seen = {run.id}
    cur = run
    while cur.retry_of is not None and len(out) < 50:
        prev = await db.get(KaipokeMonthSend, cur.retry_of)
        if prev is None or prev.id in seen:
            break
        out.append(prev)
        seen.add(prev.id)
        cur = prev
    return out


def _week_clean(w: dict[str, Any]) -> bool:
    c = w.get("counts") or {}
    return (
        w.get("state") == W_DONE
        and not w.get("error")
        and not w.get("unknown_possible")
        and int(c.get("failed") or 0) == 0
        and int(c.get("unknown") or 0) == 0
    )


async def step_state(db: AsyncSession, run: KaipokeMonthSend | None, today: date) -> dict[str, Any]:
    """2 の札の状態 (§15-3)。``run`` はその月の送り始めた最後の 1 回。

    済み = 最後の 1 回が終わり、送り直しのもとの 1 回を合わせて、どの週も失敗・結果不明・
    送れなかった週・止めた週が無く、はじめの 1 回を送り始めてから、その月の明日以降の訪問を
    変えていないとき。送り直しは失敗した週だけなので、ほかの週はもとの 1 回の結果で見る。
    """
    empty: dict[str, Any] = {
        "state": "none",
        "last_sent_at": None,
        "changed_after": False,
        "run_state": None,
        "totals": None,
        "excluded": {},
        "weeks": [],
    }
    if run is None:
        return empty
    if run.state in ACTIVE_STATES:
        return {**empty, "state": run.state, "run_state": run.state}
    chain = await _chain(db, run)
    # 週ごとに、その週を送った最も新しい 1 回の結果を使う。
    effective: dict[str, dict[str, Any]] = {}
    for r in reversed(chain):
        for w in r.weeks or []:
            effective[str(w.get("week_start"))] = w
    weeks = sorted(effective.values(), key=lambda w: str(w.get("week_start")))
    t: dict[str, int] = totals(weeks)
    t["not_sent_weeks"] = sum(1 for w in weeks if w.get("state") == W_NOT_SENT)
    t["stopped_weeks"] = sum(1 for w in weeks if w.get("state") == W_STOPPED)
    excluded: dict[str, int] = {}
    for w in weeks:
        for k, n in (w.get("excluded") or {}).items():
            excluded[str(k)] = excluded.get(str(k), 0) + int(n or 0)
    origin = chain[-1]
    since = origin.started_at or run.started_at
    changed = False
    if since is not None:
        changed = await changed_after(db, run.month, since, today)
    clean = run.state == "completed" and all(_week_clean(w) for w in weeks)
    return {
        "state": "done" if clean and not changed else "not_done",
        "last_sent_at": _iso(run.finished_at),
        "changed_after": changed,
        "run_state": run.state,
        "totals": t,
        "excluded": excluded,
        # 週ごとの最新の結果 (送り直しのもとの 1 回も合わせる)。下の「最後に送った結果」もこれで出す。
        "weeks": weeks,
    }


async def actual_schedules(db: AsyncSession) -> list[dict[str, Any]]:
    """月の実績 (月の締め) の夜の予約。同じ 22 時に重なるかを画面で知らせるため。"""
    from app.models.monthly_actual import MonthlyActualRun

    rows = (
        await db.execute(
            select(MonthlyActualRun.month, MonthlyActualRun.scheduled_at)
            .where(MonthlyActualRun.scheduled_at.is_not(None))
            .order_by(MonthlyActualRun.scheduled_at)
        )
    ).all()
    return [{"month": m, "scheduled_at": _iso(at)} for m, at in rows]


async def overview(db: AsyncSession, month: str, now: datetime | None = None) -> dict[str, Any]:
    """``GET /integrations/month-send``: 動いている 1 回・その月の最後の 1 回・2 の札の状態。"""
    from app.services.kaipoke.month_status import month_status
    from app.services.kaipoke.sources import evening_warning

    await settle_stale(db, now)
    active = await active_run(db)
    latest = await latest_run(db, month)
    ended = await last_schedule_end(db, month, latest)
    today = jst_today(now)
    step = await step_state(db, latest, today)
    if active is not None and active.month == month and active.state == "scheduled":
        # 予約中でも、前に送った結果 (最後に送った日時・残り) はそのまま返す。
        step = {**step, "state": "scheduled"}
    # 送っている途中は出さない (控えが動き続けるため)。
    send_check = empty_send_check()
    if active is None or active.state != "running":
        send_check = (await month_status(db, month, now))["send_check"]
    return {
        "month": month,
        "active": run_view(active, by_name=await _by_name(db, active)) if active else None,
        "latest": run_view(latest, by_name=await _by_name(db, latest)) if latest else None,
        # 送り始める前に取り消した・取り下げた最後の予約 (「最後に送った」とは分けて出す)。
        "last_schedule": (
            run_view(ended, by_name=await _by_name(db, ended)) if ended is not None else None
        ),
        "step": step,
        "actual_schedules": await actual_schedules(db),
        "evening_warning": evening_warning(now),
        "send_check": send_check,
    }


# --- 始める・予約・止める・送り直す ----------------------------------------------------------


async def _locked_create(
    db: AsyncSession, build: Callable[[], KaipokeMonthSend], *, kaipoke_free: bool = False
) -> KaipokeMonthSend:
    """「動いている 1 回が無い」を確かめて作る (同時に押されても 1 本だけ)。commit する。

    ``kaipoke_free`` のときは、カイポケのほかのジョブが無いことも鍵の中で確かめる
    (週ごとの送信は同じ鍵を持ったままジョブを作るので、ここで見えないジョブは無い)。
    """
    async with _START_LOCK:
        await _take_start_lock(db)
        if kaipoke_free:
            try:
                await _ensure_kaipoke_free(db)
            except MonthSendError:
                await db.rollback()
                raise
        other = await active_run(db)
        if other is not None:
            await db.rollback()
            raise MonthSendError(
                409,
                "ほかの月をまとめて送る予定が入っています。終わるか、止めてからもう一度押してください",
            )
        run = build()
        db.add(run)
        await db.commit()
        return run


async def _ensure_kaipoke_free(db: AsyncSession) -> None:
    from app.services.kaipoke.sources import active_rpa_jobs

    if await active_rpa_jobs(db):
        raise MonthSendError(
            409, "カイポケのほかの送信・取り込みが動いています。終わってからもう一度押してください"
        )


async def start(
    db: AsyncSession,
    *,
    month: str,
    mode: str,
    user_id: uuid.UUID,
    only_weeks: list[str] | None = None,
    retry_of: uuid.UUID | None = None,
    now: datetime | None = None,
) -> KaipokeMonthSend:
    """すぐ送る (state=running・週を決める) か、今夜 22 時に予約する (state=scheduled)。"""
    current = now or datetime.now(UTC)
    today = jst_today(current)
    if month not in selectable_months(today):
        raise MonthSendError(422, "送れるのは、いまの月から 3 か月先までの月です")
    if mode not in ("now", "tonight"):
        raise MonthSendError(422, "送り方は「すぐ送る」か「今夜 22 時に送る」です")
    await settle_stale(db, current)
    weeks: list[dict[str, Any]] = []
    if mode == "now":
        weeks = _pick_weeks(month, today, only_weeks)
        if not weeks:
            raise MonthSendError(422, "明日から月末までに、送る日がありません")

    def build() -> KaipokeMonthSend:
        return KaipokeMonthSend(
            month=month,
            mode=mode,
            state="running" if mode == "now" else "scheduled",
            scheduled_at=None if mode == "now" else next_tonight(current),
            started_at=current if mode == "now" else None,
            heartbeat_at=current if mode == "now" else None,
            only_weeks=only_weeks,
            retry_of=retry_of,
            weeks=weeks,
            created_by_user_id=user_id,
        )

    return await _locked_create(db, build, kaipoke_free=mode == "now")


def _pick_weeks(month: str, today: date, only_weeks: list[str] | None) -> list[dict[str, Any]]:
    weeks = weeks_of_month(month, today)
    if only_weeks is not None:
        wanted = set(only_weeks)
        weeks = [w for w in weeks if w["week_start"] in wanted]
    return weeks


async def retry(
    db: AsyncSession, *, run_id: uuid.UUID, mode: str, user_id: uuid.UUID
) -> KaipokeMonthSend:
    """失敗した週だけで新しい 1 回を作る。"""
    run = await db.get(KaipokeMonthSend, run_id, populate_existing=True)
    if run is None:
        raise MonthSendError(404, "この送信の記録が見つかりません")
    if run.state in ACTIVE_STATES:
        raise MonthSendError(409, "まだ送っている途中です。終わってから押してください")
    targets = retry_weeks(run)
    if not targets:
        raise MonthSendError(422, "もう一度送る週はありません")
    return await start(
        db, month=run.month, mode=mode, user_id=user_id, only_weeks=targets, retry_of=run.id
    )


async def _cancel_if_scheduled(db: AsyncSession, run_id: uuid.UUID) -> bool:
    """予約中のときだけ取り消す (同時に始まったら何もしない)。commit しない。"""
    now = datetime.now(UTC)
    res = await db.execute(
        update(KaipokeMonthSend)
        .where(KaipokeMonthSend.id == run_id, KaipokeMonthSend.state == "scheduled")
        .values(state="cancelled", finished_at=now, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(res, "rowcount", 0))


async def request_stop(db: AsyncSession, *, run_id: uuid.UUID) -> KaipokeMonthSend:
    """［止める］: 予約中なら取り消し、送っている途中なら印を付ける (commit する)。

    状態を読んでから書くのではなく、状態を条件にして書く (予約が始まった・終わった直後に
    押されても、取り消した予約が動き出したり、終わった 1 回に印が付いたりしない)。
    """
    if not await _cancel_if_scheduled(db, run_id):
        now = datetime.now(UTC)
        res = await db.execute(
            update(KaipokeMonthSend)
            .where(KaipokeMonthSend.id == run_id, KaipokeMonthSend.state == "running")
            .values(stop_requested=True, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if not getattr(res, "rowcount", 0):
            await db.rollback()
            if await _load(db, run_id) is None:
                raise MonthSendError(404, "この送信の記録が見つかりません")
            raise MonthSendError(409, "もう終わっています")
    await db.commit()
    run = await _load(db, run_id)
    assert run is not None
    return run


async def cancel_schedule(db: AsyncSession, *, run_id: uuid.UUID) -> KaipokeMonthSend:
    if not await _cancel_if_scheduled(db, run_id):
        await db.rollback()
        if await _load(db, run_id) is None:
            raise MonthSendError(404, "この送信の記録が見つかりません")
        raise MonthSendError(409, "予約ではありません（もう送り始めたか、終わっています）")
    await db.commit()
    run = await _load(db, run_id)
    assert run is not None
    return run


@dataclass
class DueTick:
    started: list[str]
    waiting: list[str]
    dropped: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {"started": self.started, "waiting": self.waiting, "dropped": self.dropped}


async def run_due(
    db: AsyncSession, now: datetime | None = None, *, client: KaipokeClient | None = None
) -> DueTick:
    """予約の時刻を過ぎた 1 回を始める (cron から)。呼び出し側は ``started`` を背景で流す。

    ほかのカイポケの操作が動いていれば次の回まで待つ。3 時間を過ぎたら取り下げて知らせる。
    ``client`` を渡すと、カイポケの確認画面で止まっている間も同じように待つ (予約は残し、
    解けたら次の回に始める。3 時間を過ぎたら、止めていたことを理由に書いて取り下げる)。
    """
    from app.services.kaipoke.sources import active_rpa_jobs

    current = now or datetime.now(UTC)
    tick = DueTick(started=[], waiting=[], dropped=[])
    # 見張りが止まった 1 回を先に閉じる (残っていると、誰も画面を開くまで止めが外れない)。
    await settle_stale(db, current)
    run = await db.scalar(
        select(KaipokeMonthSend)
        .where(
            KaipokeMonthSend.state == "scheduled",
            KaipokeMonthSend.scheduled_at.is_not(None),
            KaipokeMonthSend.scheduled_at <= current,
        )
        .order_by(KaipokeMonthSend.scheduled_at)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if run is None:
        return tick
    stop = await read_human_check(client) if client is not None else HumanCheckState()
    at = _aware(run.scheduled_at)
    if at is not None and current - at > SCHEDULE_GIVE_UP:
        reason = "予約の時刻から 3 時間を過ぎても始められませんでした（送っていません）"
        if stop.blocked:
            reason += f"。{stop.message}"
        if await _drop(db, run, reason):
            tick.dropped.append(str(run.id))
        return tick
    if stop.blocked:
        tick.waiting.append(str(run.id))
        return tick
    # 週ごとの送信がジョブを作る間は待つ (同じ鍵・下の commit で外れる)。
    try:
        await _take_start_lock(db)
    except MonthSendError:  # 鍵が 10 秒で取れない → 次の回に
        tick.waiting.append(str(run.id))
        return tick
    if await active_rpa_jobs(db):
        await db.commit()
        tick.waiting.append(str(run.id))
        return tick
    weeks = _pick_weeks(run.month, jst_today(current), run.only_weeks)
    if not weeks:
        if await _drop(db, run, "明日から月末までに、送る日がありませんでした"):
            tick.dropped.append(str(run.id))
        return tick
    # 予約のままのときだけ始める (読んだ後に取り消されたら始めない)。
    res = await db.execute(
        update(KaipokeMonthSend)
        .where(KaipokeMonthSend.id == run.id, KaipokeMonthSend.state == "scheduled")
        .values(
            state="running",
            started_at=current,
            heartbeat_at=current,
            weeks=weeks,
            updated_at=current,
        )
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    if getattr(res, "rowcount", 0):
        tick.started.append(str(run.id))
    return tick


async def _drop(db: AsyncSession, run: KaipokeMonthSend, reason: str) -> bool:
    """予約を取り下げて知らせる。予約のままのときだけ (取り消された後なら何もしない)。"""
    from app.services.checkin.notify import _active_admin_manager_users, _create_idempotent

    now = datetime.now(UTC)
    res = await db.execute(
        update(KaipokeMonthSend)
        .where(KaipokeMonthSend.id == run.id, KaipokeMonthSend.state == "scheduled")
        .values(state="failed", finished_at=now, error=reason, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    if not getattr(res, "rowcount", 0):
        await db.commit()
        return False
    y, m = run.month.split("-")
    await _create_idempotent(
        db,
        users=await _active_admin_manager_users(db),
        type_="kaipoke_month_send",
        reference_type="kaipoke_month_send",
        reference_id=run.id,
        title=f"{int(y)}年{int(m)}月の予定をまとめて送る予約を取り下げました",
        body=f"理由: {reason}\nカイポケ連携の「月末の準備」から、もう一度送ってください。",
    )
    await db.commit()
    return True


# --- 送る (背景) ------------------------------------------------------------------------


@dataclass
class Steps:
    """週ごとの 1 歩 (試験で差し替える)。既定は ``default_steps`` (今の口の関数を呼ぶ)。"""

    #: カイポケが塞がっていれば理由、空いていれば None。確認画面で止まっていれば
    #: ``KaipokeHumanCheckError`` (``diff``・``apply`` も同じ)。
    busy: Callable[[AsyncSession], Awaitable[str | None]]
    #: 読み直して比べる → シートの id。StepConflictError / StepFailedError。
    diff: Callable[[AsyncSession, User, date], Awaitable[uuid.UUID]]
    #: 選んだ月の日だけ送る → 送信のジョブの id。StepConflictError / StepFailedError / StepNothingError。
    apply: Callable[[AsyncSession, User, uuid.UUID, str], Awaitable[uuid.UUID]]
    #: 送信が終わるまで 1 回見る → (終わったか, 処理した件数, 全件数)。
    poll: Callable[[AsyncSession, User, uuid.UUID], Awaitable[tuple[bool, int | None, int | None]]]
    #: いま送っている送信を止める。
    stop_job: Callable[[AsyncSession, User, uuid.UUID], Awaitable[None]]


def default_steps(client: KaipokeClient) -> Steps:
    """今の口の関数 (``diff-local``・``apply``・``reconcile-jobs``・``jobs/{id}/stop``) を呼ぶ。"""
    from fastapi import HTTPException

    from app.api.v1 import integrations as api
    from app.schemas.integrations import IntegrationApplyRequest, IntegrationDiffRequest
    from app.services.kaipoke.sources import _rpa_busy_reason
    from app.services.kaipoke_client import KaipokeApiError

    async def busy(db: AsyncSession) -> str | None:
        return await _rpa_busy_reason(db, client, job_id=None)

    async def diff(db: AsyncSession, user: User, monday: date) -> uuid.UUID:
        payload = IntegrationDiffRequest(
            month=_ym(monday), week_start=monday, week_end=monday + timedelta(days=6)
        )
        try:
            res = await api.trigger_diff_local(payload, db, user, client)
        except HTTPException as exc:
            await db.rollback()
            if isinstance(exc.__cause__, KaipokeHumanCheckError):
                raise exc.__cause__ from exc
            if exc.status_code == 409:
                raise StepConflictError(str(exc.detail)) from exc
            raise StepFailedError("カイポケを読み直せませんでした") from exc
        return res.sheet_id

    async def apply(db: AsyncSession, user: User, sheet_id: uuid.UUID, month: str) -> uuid.UUID:
        payload = IntegrationApplyRequest(sheet_id=sheet_id, dry_run=False, month=month)
        try:
            res = await api.trigger_apply(payload, db, user, client)
        except HTTPException as exc:
            await db.rollback()
            if isinstance(exc.__cause__, KaipokeHumanCheckError):
                raise exc.__cause__ from exc
            if exc.status_code == 409:
                raise StepConflictError(str(exc.detail)) from exc
            if exc.status_code == 422:
                raise _nothing_from_detail(str(exc.detail)) from exc
            raise StepFailedError("カイポケへ送れませんでした") from exc
        return res.job_id

    async def poll(
        db: AsyncSession, user: User, job_id: uuid.UUID
    ) -> tuple[bool, int | None, int | None]:
        status = await db.scalar(select(KaipokeJob.status).where(KaipokeJob.id == job_id))
        await db.commit()
        if status not in _ACTIVE_JOB:
            return True, None, None
        try:
            raw = await client.status()
            if bool((raw.get("current_task") or {}).get("running")):
                ap = await client.apply_result()
                prog = ap.get("progress") or {}
                done, total = prog.get("processed"), prog.get("total")
                return (
                    False,
                    done if isinstance(done, int) else None,
                    total if isinstance(total, int) else None,
                )
            # 空いた: 今の cron (reconcile-jobs) と同じ決め方で、この週の送信を決着させる
            # (行ごとの結果も書く)。いちばん新しいジョブではなく、この週のジョブを閉じる。
            ap = await client.apply_result()
            payload = ap if ap.get("status") in ("completed", "error") else None
            await api._reconcile_latest_job(
                db, kaipoke_idle=True, result_payload=payload, job_id=job_id
            )
        except KaipokeApiError:
            return False, None, None
        status = await db.scalar(select(KaipokeJob.status).where(KaipokeJob.id == job_id))
        await db.commit()
        return status not in _ACTIVE_JOB, None, None

    async def stop_job(db: AsyncSession, user: User, job_id: uuid.UUID) -> None:
        try:
            await api.stop_integration_job(job_id, db, user, client)
        except HTTPException:
            await db.rollback()

    return Steps(busy=busy, diff=diff, apply=apply, poll=poll, stop_job=stop_job)


def _nothing_from_detail(detail: str) -> StepNothingError:
    """``apply`` の 422 (送る行が無い) を、ふつうの言葉の「送らなかった」に言い換える。"""
    if "送っていない行はありません" in detail or "No items" in detail:
        return StepNothingError("送る予定はありませんでした")
    if "過去日" in detail:
        return StepNothingError("今日と過ぎた日の分だけでした（送りません）")
    if "担当なし" in detail:
        return StepNothingError(
            "担当が決まっていない予定だけでした。担当を決めてから送ります", attention=True
        )
    if INCOMPLETE_REASON in detail:
        return StepNothingError(
            "登録に抜けがある予定だけでした。職員・患者様の登録と時刻を合わせてから送ります",
            attention=True,
        )
    if "月境界" in detail:
        return StepNothingError(
            "月をまたいで日付を変えた予定だけでした。カイポケで手で合わせてください",
            attention=True,
        )
    if "送信対象外" in detail:
        return StepNothingError(
            "自動で送れない種類の予定だけでした。カイポケで手で入れてください", attention=True
        )
    return StepNothingError("この週は送れる予定がありませんでした", attention=True)


async def _load(db: AsyncSession, run_id: uuid.UUID) -> KaipokeMonthSend | None:
    return await db.get(KaipokeMonthSend, run_id, populate_existing=True)


async def _save(db: AsyncSession, run_id: uuid.UUID, **values: Any) -> bool:
    """``running`` のときだけ書き換えて commit する。見張りの印 (heartbeat) も書く。"""
    now = datetime.now(UTC)
    written = await db.execute(
        update(KaipokeMonthSend)
        .where(KaipokeMonthSend.id == run_id, KaipokeMonthSend.state == "running")
        .values(**values, heartbeat_at=now, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return bool(getattr(written, "rowcount", 0))


async def _stop_requested(db: AsyncSession, run_id: uuid.UUID) -> bool:
    row = await db.execute(
        select(KaipokeMonthSend.stop_requested, KaipokeMonthSend.state).where(
            KaipokeMonthSend.id == run_id
        )
    )
    got = row.first()
    await db.commit()
    return got is None or bool(got[0]) or got[1] != "running"


class _StoppedError(Exception):
    pass


async def _sleep_watching(db: AsyncSession, run_id: uuid.UUID, seconds: float) -> None:
    """待つ (止める印を見ながら)。止める印があれば ``_StoppedError``。"""
    remaining = seconds
    while True:
        step = min(POLL_SECONDS, remaining)
        await asyncio.sleep(step)
        remaining -= step
        if await _stop_requested(db, run_id):
            raise _StoppedError
        await _save(db, run_id)
        if remaining <= 0 or step <= 0:
            return


async def count_job(db: AsyncSession, job_id: uuid.UUID, *, stopped: bool) -> dict[str, Any]:
    """送信のジョブの行ごとの結果を数える (``kaipoke_job_items`` が正)。"""
    items = (
        await db.scalars(
            select(KaipokeJobItem)
            .where(KaipokeJobItem.job_id == job_id)
            .order_by(KaipokeJobItem.seq)
            .execution_options(populate_existing=True)
        )
    ).all()
    await db.commit()
    counts = {"sent": 0, "failed": 0, "unknown": 0, "excluded": 0, "past": 0}
    excluded: dict[str, int] = {}
    failures: list[dict[str, Any]] = []
    for it in items:
        c = it.content or {}
        if c.get("kind") != "row":
            continue
        status = str(it.status or c.get("outcome") or "")
        reason = c.get("reason")
        if status in ("success", "skipped", "completed"):
            counts["sent"] += 1
            continue
        if status == "excluded":
            if reason == "past":
                counts["past"] += 1
            else:
                counts["excluded"] += 1
                excluded[str(reason)] = excluded.get(str(reason), 0) + 1
            continue
        if status == "failed":
            outcome, label = "failed", _PLAIN_REASONS.get(str(reason), _FAILED_DEFAULT)
        else:
            # unknown・止めたときにまだ結果の無かった行 (pending) は、書けたか分からない。
            code = "stopped" if (stopped and status == "pending") else str(reason)
            outcome, label = "unknown", _PLAIN_REASONS.get(code, _UNKNOWN_DEFAULT)
        counts[outcome] += 1
        if len(failures) < FAILURE_ROWS_MAX:
            after = c.get("after") or {}
            before = c.get("before") or {}
            failures.append(
                {
                    "date": c.get("date"),
                    "start": c.get("start") or None,
                    "user_name": c.get("user_name") or "",
                    "staff_name": after.get("staff1") or before.get("staff1") or "",
                    "action": c.get("action"),
                    "outcome": outcome,
                    "reason": label,
                }
            )
    return {"counts": counts, "excluded": excluded, "failures": failures}


async def _stopped_by_human_check(db: AsyncSession, job_id: uuid.UUID) -> bool:
    summary = await db.scalar(select(KaipokeJob.result_summary).where(KaipokeJob.id == job_id))
    await db.commit()
    return (summary or {}).get("error_code") == HUMAN_CHECK_CODE


async def _send_week(
    db: AsyncSession,
    run_id: uuid.UUID,
    weeks: list[dict[str, Any]],
    idx: int,
    month: str,
    user: User,
    steps: Steps,
) -> str | None:
    """1 週を送る。戻り値: None (次へ) / "stopped" / "timeout" / "human_check"。

    ``weeks[idx]`` を書き換える。
    """
    week = weeks[idx]
    monday = date.fromisoformat(week["week_start"])

    async def save() -> None:
        await _save(db, run_id, weeks=[dict(w) for w in weeks])

    conflicts = 0
    job_id: uuid.UUID | None = None
    while job_id is None:
        # カイポケが空くのを待つ (30 秒おき・最大 10 回)。
        reason = await steps.busy(db)
        tries = 0
        while reason is not None and tries < IDLE_WAIT_TRIES:
            tries += 1
            await _sleep_watching(db, run_id, IDLE_WAIT_SECONDS)
            reason = await steps.busy(db)
        try:
            if reason is not None:
                raise StepConflictError(reason)
            week["state"] = W_READING
            await save()
            sheet_id = await steps.diff(db, user, monday)
            week["sheet_id"] = str(sheet_id)
            week["state"] = W_SENDING
            await save()
            job_id = await steps.apply(db, user, sheet_id, month)
        except StepConflictError:
            conflicts += 1
            if conflicts >= 2:
                week.update(state=W_FAILED, error=MSG_BUSY)
                await save()
                return None
            week["retried"] = True
            week["state"] = W_WAITING
            await save()
            await _sleep_watching(db, run_id, CONFLICT_WAIT_SECONDS)
        except StepNothingError as exc:
            week.update(state=W_DONE, note=exc.note, attention=exc.attention)
            week["counts"] = {"sent": 0, "failed": 0, "unknown": 0, "excluded": 0, "past": 0}
            await save()
            return None
        except StepFailedError as exc:
            week.update(state=W_FAILED, error=str(exc))
            await save()
            return None

    week["apply_job_id"] = str(job_id)
    await save()

    deadline = datetime.now(UTC) + timedelta(minutes=WEEK_DEADLINE_MINUTES)
    outcome: str | None = None
    while True:
        await asyncio.sleep(POLL_SECONDS)
        if await _stop_requested(db, run_id):
            await steps.stop_job(db, user, job_id)
            outcome = "stopped"
            break
        finished, processed, total = await steps.poll(db, user, job_id)
        if finished:
            status = await db.scalar(select(KaipokeJob.status).where(KaipokeJob.id == job_id))
            await db.commit()
            if status == "cancelled":
                # 上の 1 行の［止める］などで、送信が止められた = 月の送信も止める。
                await _save(db, run_id, stop_requested=True)
                outcome = "stopped"
            elif status == "failed" and await _stopped_by_human_check(db, job_id):
                outcome = HUMAN_CHECK_CODE
            break
        if processed is not None or total is not None:
            week["processed"], week["total"] = processed, total
        await save()
        if datetime.now(UTC) >= deadline:
            outcome = "timeout"
            break

    result = await count_job(db, job_id, stopped=outcome in ("stopped", "timeout"))
    week.update(result)
    c = result["counts"]
    sent_rows = c["sent"] + c["failed"] + c["unknown"]
    week["total"] = sent_rows
    ended = outcome in (None, HUMAN_CHECK_CODE)
    week["processed"] = sent_rows if ended else week.get("processed")
    if outcome == "stopped":
        week["state"] = W_STOPPED
    elif outcome == "timeout":
        week.update(state=W_FAILED, error=MSG_TIMEOUT, unknown_possible=True)
    else:
        week["state"] = W_FAILED if c["failed"] > 0 else W_DONE
    week["attention"] = bool(result["excluded"])
    await save()
    return outcome


async def run_month_send(
    db: AsyncSession, run_id: uuid.UUID, steps: Steps
) -> KaipokeMonthSend | None:
    """1 回の本体: 週ごとに順に送り、決着させる。"""
    token = _IN_RUNNER.set(True)
    try:
        return await _run_month_send(db, run_id, steps)
    finally:
        _IN_RUNNER.reset(token)


async def _run_month_send(
    db: AsyncSession, run_id: uuid.UUID, steps: Steps
) -> KaipokeMonthSend | None:
    run = await _load(db, run_id)
    if run is None or run.state != "running":
        await db.rollback()
        return run
    month = run.month
    weeks = [dict(w) for w in run.weeks or []]
    user = await db.get(User, run.created_by_user_id) if run.created_by_user_id else None
    await db.commit()
    if user is None:
        await _finish(db, run_id, weeks, state="failed", error="押した人の記録が見つかりません")
        return await _load(db, run_id)
    final_state, error = "completed", None
    try:
        for idx in range(len(weeks)):
            if weeks[idx]["state"] != W_WAITING:
                continue
            if await _stop_requested(db, run_id):
                final_state = "stopped"
                break
            outcome = await _send_week(db, run_id, weeks, idx, month, user, steps)
            if outcome == "stopped":
                final_state = "stopped"
                break
            if outcome == "timeout":
                final_state, error = "failed", MSG_TIMEOUT
                break
            if outcome == HUMAN_CHECK_CODE:
                final_state, error = "failed", HUMAN_CHECK_MESSAGE
                break
    except _StoppedError:
        final_state = "stopped"
        _back_to_waiting(weeks)
    except KaipokeHumanCheckError as exc:
        # カイポケの確認画面で止まっている: 待っても空かないので、残りの週へ進まない。
        await db.rollback()
        final_state, error = "failed", str(exc)
        _back_to_waiting(weeks)
    except asyncio.CancelledError:
        # らく助が止まるとき: 例外のときと同じに、途中の週を閉じてから終える。
        # 書きかけのトランザクションを捨ててから閉じる (止まり方によっては残っているため)。
        _close_interrupted(weeks)
        await asyncio.shield(_close_cancelled(db, run_id, weeks))
        raise
    except Exception:  # noqa: BLE001 — 黙って死なせない (running が残る)
        # 中身はログにだけ書く (画面には決まった言葉だけを出す)。
        logger.exception("month send %s failed", run_id)
        await db.rollback()
        final_state, error = "failed", MSG_CRASH
        _close_interrupted(weeks)
    await _finish(db, run_id, weeks, state=final_state, error=error)
    return await _load(db, run_id)


def _back_to_waiting(weeks: list[dict[str, Any]]) -> None:
    """まだ送っていない途中の週を待ちに戻す (``_finish`` が「送っていない」で閉じる)。"""
    for w in weeks:
        if w["state"] in (W_READING, W_SENDING) and not w.get("apply_job_id"):
            w["state"] = W_WAITING


async def _close_cancelled(
    db: AsyncSession, run_id: uuid.UUID, weeks: list[dict[str, Any]]
) -> None:
    try:
        await db.rollback()
        await _finish(db, run_id, weeks, state="failed", error=MSG_STALE, reraise=True)
        return
    except Exception:  # noqa: BLE001 — 捨てられない・閉じられないときは新しいセッションで閉じる
        logger.exception("month send %s could not be closed; retrying with a new session", run_id)
    async with get_session_factory()() as fresh:
        await _finish(fresh, run_id, weeks, state="failed", error=MSG_STALE)


async def _finish(
    db: AsyncSession,
    run_id: uuid.UUID,
    weeks: list[dict[str, Any]],
    *,
    state: str,
    error: str | None,
    reraise: bool = False,
) -> None:
    """1 回を閉じる (commit する)。失敗はログだけ (``reraise`` のときは投げ直す)。"""
    for w in weeks:
        if w["state"] == W_WAITING:
            w["state"] = W_NOT_SENT
    try:
        await db.execute(
            update(KaipokeMonthSend)
            .where(KaipokeMonthSend.id == run_id, KaipokeMonthSend.state == "running")
            .values(
                state=state,
                finished_at=datetime.now(UTC),
                error=error,
                weeks=[dict(w) for w in weeks],
                updated_at=datetime.now(UTC),
            )
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    except Exception:  # noqa: BLE001 — ここはログだけ
        if reraise:
            raise
        logger.exception("month send %s could not be closed", run_id)


async def run_month_send_job(
    *, run_id: uuid.UUID, client: KaipokeClient, steps: Steps | None = None
) -> KaipokeMonthSend | None:
    """応答の後に自前のセッションで ``run_month_send`` を呼ぶ (``BackgroundTasks`` 用)。"""
    async with get_session_factory()() as db:
        return await run_month_send(db, run_id, steps or default_steps(client))


__all__ = [
    "ACTIVE_STATES",
    "EXCLUDED_LABELS",
    "MonthSendError",
    "StepConflictError",
    "StepFailedError",
    "StepNothingError",
    "Steps",
    "cancel_schedule",
    "count_job",
    "default_steps",
    "ensure_not_sending",
    "overview",
    "request_stop",
    "retry",
    "retry_weeks",
    "run_due",
    "run_month_send",
    "run_month_send_job",
    "run_view",
    "start",
    "weeks_of_month",
]
