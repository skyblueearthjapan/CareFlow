"""連携結果レポートの明細 (``kaipoke_job_items``) を組み立てて保存する。

設計書: ``docs/plans/sync-result-report-design.md`` §2。

今日の連携ジョブは ``KaipokeJob.result_summary`` に**件数しか**残さないため、
後日「どの行が失敗したのか」を再現できない。本モジュールは実書込を伴う 6 op
(``REPORTABLE_OPS``) の**行単位の結果**を ``kaipoke_job_items`` へ書き、レポート
生成 (lane ②: ``sync_report.py``) が後から読めるようにする。

``content`` (JSONB) の形はレポート側と共有する契約。共通キー::

    {"kind": "row"|"day"|"skip"|"trainee_solo"|"event",
     "direction": "outbound"|"inbound"}

``KaipokeJobItem.status`` = outcome 文字列、``error_msg`` = 人間向けの理由
(``reason_label``)、``seq`` = (日付, 開始時刻, 利用者) 順の 1..n。

本モジュールは **commit しない** (呼び出し側のトランザクションに乗る)。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, select

from app.models.kaipoke_job import KaipokeJob, KaipokeJobItem
from app.services.kaipoke.master_reconcile import normalize_person_name

# --- 辞書 (lane ②/③ が import する。名前を変えないこと) --------------------

#: 機械コード → 人間向けの日本語。未知のコードは原文をそのままラベルにする。
REASON_LABELS: dict[str, str] = {
    # 送信前に除外した理由 (らく助側の判断)
    "past": "過去日（実績保護のため送信対象外）",
    "unassigned": "担当なし（先に担当を付ける）",
    "rpa_unsupported": "RPA が准看/一般の登録に未対応",
    "month_boundary": "月境界をまたぐ日付変更（カイポケで手動対応）",
    "staff_qualification_missing": "担当の資格が未登録（職員の登録で資格を入れる）",
    "staff_qualification_ambiguous": "同じ名前の職員で資格が食い違う（職員の登録を合わせる）",
    "patient_insurance_missing": "利用者の保険が未登録（患者の登録で保険を入れる）",
    "patient_office_missing": "利用者の主担当拠点が未登録（患者の登録で拠点を入れる）",
    "visit_time_invalid": "開始と終了の時刻が逆か同じ（予定の時刻を合わせる）",
    # RPA が返す失敗理由 (GAS_APPLY_COMPLETION_SPEC.md)
    "user_not_found": "カイポケに利用者が見つからない（氏名表記の違い等）",
    "entry_not_found": "カイポケ上で対象の予定が見つからない",
    "delete_button_not_found": "削除ボタンが表示されない",
    "delete_not_accepted": "削除がカイポケに受け付けられない",
    "delete_not_verified": "削除の反映を確認できない",
    "staff_select_not_shown": "職員欄が表示されない",
    "register_failed": "登録が完了しない",
    # 担当の職種が決まらない行は登録しない・元の予定も消さない (2026-12-24)。
    "job_division_unset": (
        "担当の職種が分からない（何も変えていない。職員の登録で職種を確かめる）"
    ),
    "job_division_mismatch": (
        "担当の職種がらく助とカイポケで違う（何も変えていない。両方の職員の登録を確かめる）"
    ),
    "staff_not_found": "カイポケの職員の一覧に担当が見つからない（職員の登録・氏名表記を確かめる）",
    "add_failed_nothing_deleted": "追加に失敗（旧行は無傷）",
    "old_row_remains_duplicate": "追加成功・旧行の削除失敗（二重・要手動削除）",
    "add_failed_rolled_back": "追加失敗・元の予定を再追加済み",
    "rolled_back_without_staff": "追加失敗・元の予定を再追加済みだが担当が空（要手動で担当を入れる）",
    # 請求区分変更 (正看⇄准看) の行は RPA が「削除 → 再追加」で処理する。その
    # 再追加が失敗し、変更前のサービス内容 (service_type_from) で元に戻した場合。
    "grade_change_rollback": "請求区分変更の再追加に失敗・元の予定を再追加済み",
    "add_failed_row_lost": "追加失敗・元の予定も消失（要手動復元）",
    "add_may_have_registered": "追加が登録済みの可能性（要目視）",
    "add_failed_old_row_intact": "追加失敗・旧行は残存",
    "invalid_date_from": "変更前日付が不正",
    "unknown": "不明",
    # 直接送信 (http) が返す理由。送った後の確かめの失敗 (verify_failed 等) は
    # reason ではなく message の頭に付くので、ここには持たない。
    "already_applied": "カイポケに同じ予定が既にある（送信不要）",
    # 日付の変更で、新しい日にもう同じ行がある (動かすと 2 行になるので書いていない)。
    "new_date_row_exists": (
        "新しい日に同じ予定がすでにあるため送っていません（どちらを残すか確かめてください）"
    ),
    # 送っていない行 (書いていない)。RPA・直接送信とも reason は
    # not_attempted_page_broken で、直接送信は message で止めた訳を分ける。
    # 後者は本モジュールが message から付け替えるコード。
    "not_attempted_page_broken": "通信・画面の失敗が続いたため送っていない",
    "not_attempted_after_unknown": "前の行が書けたか分からないため送っていない",
    # 本モジュールが付ける理由
    "no_rpa_result": "RPA から結果が返らなかった（要目視）",
    "human_check": "カイポケの確認画面が出たため、送っていません",
    "login_lost": "カイポケとのつながりが切れたため送っていない",
    "login_held": "今のつながり方では送れない処理のため送っていない",
    # イベントをカイポケから消す (kaipoke-event-delete-design-2026-12-06 §3-4)。
    "already_gone": "カイポケにもう無かった（消す必要なし）",
    "shared_detail": (
        "続いた日（2 日以上）のイベントのため送っていません。カイポケで消してください"
    ),
    "event_expect_mismatch": ("カイポケ側で時刻か名前が変わっています。カイポケで確かめてください"),
    "delete_not_enabled": "カイポケの削除がまだ使えない設定のため送っていません",
    "event_delete_guard": "1 回に送る削除が多すぎるため、どれも送っていません（3 件まで）",
    "no_delete_result": (
        "削除の結果が返りませんでした。消せていない扱いにし、次の［カイポケへ送る］にまた出します"
    ),
}

#: op → 画面/レポートの見出し。FE の 2 箇所の辞書もここへ寄せる (設計 §2)。
OP_LABELS: dict[str, str] = {
    "apply": "訪問をカイポケへ送信",
    "events-outbound": "イベントをカイポケへ送信",
    "apply-inbound": "カイポケの差分を取込",
    "smart-apply": "カイポケから取込（自動判別）",
    "replace-inbound": "カイポケから置換取込",
    "apply-events": "イベントを取込",
    "diff-local": "差分計算",
    "diff-inbound": "取込差分計算",
    "events-preview": "イベント取込プレビュー",
    "smart-preview": "取込プレビュー",
    "export": "カイポケ現況の取得",
    "expand": "月間展開",
    "diff": "差分計算(RPA)",
    "login-test": "接続テスト",
}

#: 明細を保存しレポートボタンを出す op (= 実書込の 6 op)。
REPORTABLE_OPS: set[str] = {
    "apply",
    "apply-inbound",
    "smart-apply",
    "replace-inbound",
    "apply-events",
    "events-outbound",
}

#: らく助 → カイポケ の向き。それ以外は取込 (inbound) 扱い。
OUTBOUND_OPS: set[str] = {"apply", "events-outbound"}


def reason_label(code: str | None) -> str | None:
    """機械コード → 日本語ラベル。未知コードは原文を返す (情報を捨てない)。"""
    if not code:
        return None
    return REASON_LABELS.get(code, code)


def op_label(op: str | None) -> str:
    return OP_LABELS.get(op or "", op or "")


def op_direction(op: str | None) -> str:
    return "outbound" if op in OUTBOUND_OPS else "inbound"


def executor_name(user: Any) -> str:
    """実行者の表示名: username → スタッフ名 → メールのローカル部 → ''。"""
    if user is None:
        return ""
    username = (getattr(user, "username", None) or "").strip()
    if username:
        return username
    staff = getattr(user, "staff", None)
    staff_name = (getattr(staff, "name", None) or "").strip() if staff is not None else ""
    if staff_name:
        return staff_name
    email = (getattr(user, "email", None) or "").strip()
    return email.split("@", 1)[0] if email else ""


def build_report_meta(op: str | None, *, user: Any) -> dict[str, str]:
    """``result_summary["report_meta"]`` の中身 (レポートの表紙が使う)。"""
    return {
        "direction": op_direction(op),
        "op_label": op_label(op),
        "executor_name": executor_name(user),
    }


# --- content ビルダー (純関数) ----------------------------------------------


def _side(raw: dict[str, Any] | None) -> dict[str, str] | None:
    """CorrectionSheetItem の before/after dict → レポート用の平坦な 6 キー。"""
    if not raw:
        return None
    return {
        "date": str(raw.get("date") or ""),
        "start": str(raw.get("start_time") or ""),
        "end": str(raw.get("end_time") or ""),
        "staff1": str(raw.get("staff1") or ""),
        "staff2": str(raw.get("staff2") or ""),
        "service": str(raw.get("service_type") or ""),
    }


def _prefer(after: dict[str, str] | None, before: dict[str, str] | None, key: str) -> str:
    """after 優先 (空なら before)。行の見出し時刻・利用者の決め方。"""
    for side in (after, before):
        if side:
            val = side.get(key) or ""
            if val:
                return val
    return ""


def row_content(
    *,
    direction: str,
    action: str,
    user_name: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    resolved_date: date | None,
    outcome: str,
    reason: str | None = None,
    sheet_item_id: str | None = None,
    visit_id: str | None = None,
) -> dict[str, Any]:
    """訪問 1 行分の ``content`` (kind='row'・送信/取込 共通)。"""
    b = _side(before)
    a = _side(after)
    return {
        "kind": "row",
        "direction": direction,
        "date": resolved_date.isoformat() if resolved_date is not None else None,
        "start": _prefer(a, b, "start"),
        "end": _prefer(a, b, "end"),
        "user_name": user_name,
        "action": action,
        "before": b,
        "after": a,
        "outcome": outcome,
        "reason": reason,
        "reason_label": reason_label(reason),
        "ref": {"sheet_item_id": sheet_item_id, "visit_id": visit_id},
    }


def row_content_from_sheet_item(
    item: Any,
    *,
    direction: str,
    resolved_date: date | None,
    outcome: str,
    reason: str | None = None,
    action: str | None = None,
) -> dict[str, Any]:
    """CorrectionSheetItem → kind='row' の content。"""
    before = item.before or {}
    after = item.after or {}
    user_name = str(after.get("user_name") or before.get("user_name") or "")
    return row_content(
        direction=direction,
        action=action or str(item.action),
        user_name=user_name,
        before=item.before,
        after=item.after,
        resolved_date=resolved_date,
        outcome=outcome,
        reason=reason,
        sheet_item_id=str(item.id),
    )


#: InboundItemResult.outcome → (レポートの outcome, 表示 action)
_INBOUND_OUTCOME: dict[str, tuple[str, str]] = {
    "cancelled": ("success", "cancel"),
    "updated": ("success", "update"),
    "added": ("success", "add"),
    "skipped": ("skipped", ""),
    "failed": ("failed", ""),
}

#: sheet item の action → 取込側の表示 action (skipped/failed で使う)
_INBOUND_ACTION_FALLBACK: dict[str, str] = {
    "delete": "cancel",
    "edit": "update",
    "date_change": "date_change",
    "add": "add",
}


def row_content_from_inbound_result(result: Any, item: Any | None) -> dict[str, Any]:
    """InboundItemResult (+ 元の CorrectionSheetItem) → kind='row' の content。"""
    outcome, action = _INBOUND_OUTCOME.get(str(result.outcome), ("failed", ""))
    if not action:
        action = _INBOUND_ACTION_FALLBACK.get(str(result.action), str(result.action))
    resolved: date | None = None
    raw_date = str(getattr(result, "date", "") or "")
    if raw_date:
        try:
            resolved = date.fromisoformat(raw_date)
        except ValueError:
            resolved = None
    before = item.before if item is not None else None
    after = item.after if item is not None else None
    user_name = str(getattr(result, "patient_name", "") or "")
    if not user_name:
        user_name = str((after or {}).get("user_name") or (before or {}).get("user_name") or "")
    reason = str(getattr(result, "detail", "") or "") or None
    return row_content(
        direction="inbound",
        action=action,
        user_name=user_name,
        before=before,
        after=after,
        resolved_date=resolved,
        outcome=outcome,
        reason=reason,
        sheet_item_id=str(result.item_id),
    )


def day_content(
    *, target_date: date | str, wiped: int, inserted: int, sunday_skipped: bool = False
) -> dict[str, Any]:
    """置換取込の「日」1 件 (kind='day')。"""
    return {
        "kind": "day",
        "direction": "inbound",
        "date": target_date.isoformat() if isinstance(target_date, date) else str(target_date),
        "wiped": int(wiped),
        "inserted": int(inserted),
        "sunday_skipped": bool(sunday_skipped),
    }


def skip_content(skip: Any) -> dict[str, Any]:
    """ReplaceSkip → kind='skip' の content。"""
    reason = str(getattr(skip, "reason", "") or "") or None
    return {
        "kind": "skip",
        "direction": "inbound",
        "date": str(getattr(skip, "date", "") or ""),
        "start": str(getattr(skip, "start", "") or ""),
        "user_name": str(getattr(skip, "user_name", "") or ""),
        "staff_name": str(getattr(skip, "staff_name", "") or ""),
        "reason": reason,
        "reason_label": reason_label(reason),
    }


def trainee_solo_content(staff_name: str, count: int) -> dict[str, Any]:
    return {
        "kind": "trainee_solo",
        "direction": "inbound",
        "staff_name": str(staff_name),
        "count": int(count),
    }


def replace_contents(result: Any) -> list[dict[str, Any]]:
    """ReplaceResult → 日 / スキップ / 新人単独 の content 一式 (置換取込)。

    日単位の内訳は ``ReplaceResult.per_day`` (置換で触った日だけ) を使う。
    日曜行を落とした週は、日曜の日付で ``sunday_skipped=True`` の 1 件を足す。
    """
    contents: list[dict[str, Any]] = []
    per_day: dict[date, dict[str, int]] = getattr(result, "per_day", None) or {}
    for d in sorted(per_day):
        counts = per_day[d]
        contents.append(
            day_content(
                target_date=d,
                wiped=int(counts.get("wiped") or 0),
                inserted=int(counts.get("inserted") or 0),
            )
        )
    if int(getattr(result, "sunday_skipped", 0) or 0) > 0:
        contents.append(
            day_content(
                target_date=result.week_start + timedelta(days=6),
                wiped=0,
                inserted=0,
                sunday_skipped=True,
            )
        )
    contents.extend(skip_content(s) for s in getattr(result, "skipped", []) or [])
    contents.extend(
        trainee_solo_content(name, count)
        for name, count in sorted((getattr(result, "trainee_solo", None) or {}).items())
    )
    return contents


#: EventApplyResult.outcome → レポートの outcome
_EVENT_OUTCOME: dict[str, str] = {
    "added": "success",
    "updated": "success",
    "absorbed": "success",
    "deleted": "success",
    "skipped": "skipped",
    "failed": "failed",
    # events-outbound (RPA) 側
    "skipped_duplicate": "skipped",
    "pending": "pending",
    # イベントの削除 (カイポケにもう無かった = 消す必要がなかった)
    "already_gone": "success",
}


def event_content(
    *,
    direction: str,
    target_date: date | str,
    start: str = "",
    end: str = "",
    staff_name: str = "",
    title: str = "",
    action: str = "",
    external_id: str = "",
    outcome: str = "pending",
    reason: str | None = None,
    before: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """イベント 1 件の content (kind='event')。"""
    return {
        "kind": "event",
        "direction": direction,
        "date": target_date.isoformat() if isinstance(target_date, date) else str(target_date),
        "start": str(start or ""),
        "end": str(end or ""),
        "staff_name": str(staff_name or ""),
        "title": str(title or ""),
        "action": str(action or ""),
        "external_id": str(external_id or ""),
        "outcome": outcome,
        "reason": reason,
        "reason_label": reason_label(reason),
        "before": before,
    }


def event_content_from_apply_result(result: Any, change: Any | None = None) -> dict[str, Any]:
    """EventApplyResult (+ 入力の change) → kind='event' の content (取込)。

    EventApplyResult は時刻と変更前の値を持たないため、エコーバックされた
    ``EventsInboundChange`` (start/end/before_*) から補う。
    """
    reason = str(getattr(result, "detail", "") or "") or None
    before: dict[str, Any] | None = None
    if change is not None:
        _b = {
            "start": getattr(change, "before_start", None),
            "end": getattr(change, "before_end", None),
            "title": getattr(change, "before_title", None),
        }
        if any(v for v in _b.values()):
            before = {k: str(v or "") for k, v in _b.items()}
    return event_content(
        direction="inbound",
        target_date=str(getattr(result, "date", "") or ""),
        start=str(getattr(change, "start", "") or "") if change is not None else "",
        end=str(getattr(change, "end", "") or "") if change is not None else "",
        staff_name=str(getattr(result, "staff_name", "") or ""),
        title=str(getattr(result, "title", "") or ""),
        action=str(getattr(result, "action", "") or ""),
        external_id=str(getattr(result, "external_id", "") or ""),
        outcome=_EVENT_OUTCOME.get(str(getattr(result, "outcome", "")), "failed"),
        reason=reason,
        before=before,
    )


def event_content_from_delete_row(row: Any) -> dict[str, Any]:
    """DeleteRow (カイポケから消す控え) → kind='event' の content (送信・pending)。

    ``external_id`` には控えの id を入れる (RPA の ``external_ref`` と突き合わせる)。
    """
    return event_content(
        direction="outbound",
        target_date=row.target_date,
        start=str(getattr(row, "start", "") or ""),
        end=str(getattr(row, "end", "") or ""),
        staff_name=str(getattr(row, "staff_name", "") or ""),
        title=str(getattr(row, "title", "") or ""),
        action="delete",
        external_id=str(getattr(row, "delete_id", "") or ""),
        outcome="pending",
    )


def event_content_from_outbound_item(item: Any) -> dict[str, Any]:
    """OutboundItem (送信予定のイベント) → kind='event' の content (送信・pending)。

    RPA の結果は非同期で後から届くため、起動時は ``outcome='pending'`` で置き、
    ``finalize_event_items`` が確定させる。
    """
    return event_content(
        direction="outbound",
        target_date=item.target_date,
        start=str(getattr(item, "start", "") or ""),
        end=str(getattr(item, "end", "") or ""),
        staff_name=str(getattr(item, "staff_name", "") or ""),
        title=str(getattr(item, "title", "") or ""),
        action="add",
        external_id=str(getattr(item, "event_id", "") or ""),
        outcome="pending",
    )


# --- 並び (seq) --------------------------------------------------------------

#: 同じ日でも「日サマリ → スキップ → 新人単独」の順に出す (レポートの読み順)。
_KIND_RANK = {"row": 0, "day": 0, "event": 0, "skip": 1, "trainee_solo": 2}
_LAST_DATE = "9999-99-99"


def _sort_key(content: dict[str, Any]) -> tuple[int, str, str, str]:
    kind = str(content.get("kind") or "")
    d = content.get("date")
    name = str(content.get("user_name") or content.get("staff_name") or "")
    return (
        _KIND_RANK.get(kind, 9),
        str(d) if d else _LAST_DATE,
        str(content.get("start") or ""),
        name,
    )


def sort_contents(contents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """(日付, 開始時刻, 利用者) 順。日付なしは末尾 (安定ソート)。"""
    return sorted(contents, key=_sort_key)


# --- 保存 --------------------------------------------------------------------

#: content の kind → KaipokeJobItem.status の既定値 (row/event は outcome を使う)
_STATUS_FOR_KIND = {"day": "success", "skip": "skipped", "trainee_solo": "success"}


def _status_of(content: dict[str, Any]) -> str:
    outcome = content.get("outcome")
    if isinstance(outcome, str) and outcome:
        return outcome[:16]
    return _STATUS_FOR_KIND.get(str(content.get("kind") or ""), "completed")


async def write_job_items(db, job_id, contents: list[dict[str, Any]]) -> int:
    """ジョブの明細を丸ごと書き直す (冪等: 既存 items を消してから入れる)。

    commit はしない。戻り値 = 書いた件数。
    """
    await db.execute(delete(KaipokeJobItem).where(KaipokeJobItem.job_id == job_id))
    await db.flush()
    rows = sort_contents(contents)
    for seq, content in enumerate(rows, start=1):
        db.add(
            KaipokeJobItem(
                job_id=job_id,
                seq=seq,
                status=_status_of(content),
                content=content,
                error_msg=content.get("reason_label") or None,
            )
        )
    await db.flush()
    return len(rows)


async def _load_items(db, job_id) -> list[KaipokeJobItem]:
    return list(
        (
            await db.scalars(
                select(KaipokeJobItem)
                .where(KaipokeJobItem.job_id == job_id)
                .order_by(KaipokeJobItem.seq)
            )
        ).all()
    )


def _day_of(value: Any) -> int | None:
    """'9'/'09'/'2026-09-09' のいずれからも「日」を取り出す。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    if "-" in raw:
        raw = raw.rsplit("-", 1)[-1]
    try:
        return int(raw)
    except ValueError:
        return None


def _content_day(content: dict[str, Any]) -> int | None:
    day = _day_of(content.get("date"))
    if day is not None:
        return day
    action = str(content.get("action") or "")
    primary = "before" if action in ("delete", "edit", "date_change") else "after"
    for key in (primary, "after", "before"):
        side = content.get(key)
        if isinstance(side, dict):
            day = _day_of(side.get("date"))
            if day is not None:
                return day
    return None


#: RPA details[].status → レポートの outcome。"error" は書き込みを送った後に
#: 例外・確かめ失敗になった行 (書けたか分からない) — 失敗と言うと送り直されて
#: 二重の行ができるので「要目視」(unknown) に倒す。それ以外の未知の値は failed。
_RPA_STATUS = {
    "success": "success",
    "skipped": "skipped",
    "already_applied": "skipped",
    "error": "unknown",
}
_UNKNOWN_NOTE = "書けたか分からない（要目視）"
#: 結果不明 (status=error) の行の理由ラベル。RPA の理由コードは「失敗」寄りの
#: 言い方 (例: register_failed「登録が完了しない」) なので、要目視の行では
#: 「送ったが、書けたか分からない」に言い換えて食い違わないようにする。
_UNKNOWN_LABELS = {
    "register_failed": "変更を送ったが、書けたか分からない（要目視）",
    "add_may_have_registered": "追加を送ったが、書けたか分からない（要目視）",
    "delete_not_verified": "削除を送ったが、消えたか分からない（要目視）",
    "add_failed_row_lost": "元に戻す追加を送ったが、書けたか分からない（要目視）",
    "no_rpa_result": REASON_LABELS["no_rpa_result"],
}
_NOT_ATTEMPTED = "not_attempted_page_broken"
_NOT_ATTEMPTED_AFTER_UNKNOWN = "not_attempted_after_unknown"
_HUMAN_CHECK = "human_check"
#: 止めた訳を言う RPA の文 → 理由コード。
_STOP_NOTES = {
    "確認画面が出たため": _HUMAN_CHECK,
    "ログインが切れたため": "login_lost",
    "保っているログインでは動かせない": "login_held",
}
#: 止めた訳の理由コード → 画面の文 (月の送信・休みの送信)。
STOP_LABELS: dict[str, str] = {
    "human_check": "カイポケの確認画面が出たため、送っていません",
    "login_lost": "カイポケとのつながりが切れたため、送っていません",
    "login_held": "今のつながり方では送れない処理のため、送っていません",
}


def stop_reason(reason: str | None, message: str) -> str | None:
    """送っていない行の理由を、RPA の文で分ける。

    確認画面・ログイン切れで止まったときも、reason は not_attempted_page_broken か human_check
    (展開・月の実績) で同じため。今のログインで送れない行も not_attempted_page_broken で来る。
    """
    if reason in (_NOT_ATTEMPTED, _HUMAN_CHECK):
        for note, code in _STOP_NOTES.items():
            if note in message:
                return code
    return reason


def classify_apply_detail(detail: dict[str, Any]) -> tuple[str, str | None, str | None]:
    """RPA / 直接送信の ``details[]`` 1 行 → (outcome, reason, reason_label)。

    レポートの明細・改修前ジョブの明細・画面の「直近の実行結果」・通知が同じ
    数え方をするための 1 か所。

    - status=error → unknown (書けたか分からない・要目視)。
    - reason=not_attempted_page_broken (status=skipped) → failed。止めたために
      送っていない (書いていない) 行で、安全なスキップではない。直接送信の
      message が「前の行が書いたか分からない…」なら not_attempted_after_unknown、
      「確認画面が出たため…」なら human_check、「ログインが切れたため…」なら login_lost、
      「保っているログインでは動かせない…」なら login_held。
    - reason が空で message=already_applied → reason already_applied (スキップ)。
    """
    status = str(detail.get("status") or "")
    message = str(detail.get("message") or "")
    outcome = _RPA_STATUS.get(status, "failed")
    reason = str(detail.get("reason") or "") or None
    if reason is None and (status == "already_applied" or message == "already_applied"):
        # 直接送信は「既にある」を reason="" + message="already_applied" で返す
        reason = "already_applied"
    if reason == _NOT_ATTEMPTED:
        outcome = "failed"
        if "書いたか分からない" in message:
            reason = _NOT_ATTEMPTED_AFTER_UNKNOWN
        reason = stop_reason(reason, message)
    if outcome == "unknown":
        # 古い RPA は例外の文を reason に入れる — ラベルは言い換え、原文は reason に残す
        return outcome, reason, _UNKNOWN_LABELS.get(reason or "", _UNKNOWN_NOTE)
    return outcome, reason, reason_label(reason)


def label_apply_details(result_summary: dict[str, Any] | None) -> dict[str, Any] | None:
    """``result_summary.result.details[]`` の各行に outcome / reason_label を足した写しを返す。

    画面 (直近の実行結果) が理由を日本語で出し、結果不明を失敗と分けて数えるため。
    DB の値は変えない (返す写しだけ)。details が無ければそのまま返す。
    """
    if not isinstance(result_summary, dict):
        return result_summary
    result = result_summary.get("result")
    details = result.get("details") if isinstance(result, dict) else None
    if not isinstance(details, list):
        return result_summary
    labeled = []
    for d in details:
        if isinstance(d, dict):
            outcome, _reason, label = classify_apply_detail(d)
            d = {**d, "outcome": outcome, "reason_label": label}
        labeled.append(d)
    return {**result_summary, "result": {**result, "details": labeled}}


async def finalize_apply_items(db, job: KaipokeJob, details: list[dict[str, Any]]) -> int:
    """apply(送信) の pending 明細を RPA の ``result.details[]`` で確定させる。

    突合キーは (日, 正規化した利用者名, action) — RPA は日を「日番号の文字列」で
    返すため ISO の日付とは直接比較できない。

    突合できなかった pending 行は ``outcome='unknown'`` + ``reason='no_rpa_result'``
    にする。``pending`` のまま残すと「まだ実行中」と区別が付かず、レポートで
    黙って成功扱いに見えてしまう — 「結果が分からない = 要目視」と言い切る。
    ``details`` が空 (result_unknown のジョブ) のときも全 pending 行が unknown に
    倒れる = 呼び出し側は結果の有無に関わらず本関数を呼べばよい。

    commit はしない。戻り値 = 確定できた件数。
    """
    items = await _load_items(db, job.id)
    pending: dict[tuple[int | None, str, str], list[KaipokeJobItem]] = {}
    for it in items:
        content = it.content or {}
        if content.get("kind") != "row" or content.get("outcome") != "pending":
            continue
        key = (
            _content_day(content),
            normalize_person_name(str(content.get("user_name") or "")),
            str(content.get("action") or ""),
        )
        pending.setdefault(key, []).append(it)

    settled = 0
    for detail in details or []:
        if not isinstance(detail, dict):
            continue
        key = (
            _day_of(detail.get("date")),
            normalize_person_name(str(detail.get("user") or "")),
            str(detail.get("action") or ""),
        )
        bucket = pending.get(key)
        if not bucket:
            continue
        item = bucket.pop(0)
        outcome, reason, label = classify_apply_detail(detail)
        item.content = {
            **(item.content or {}),
            "outcome": outcome,
            "reason": reason,
            "reason_label": label,
        }
        item.status = outcome
        item.error_msg = label
        settled += 1

    for bucket in pending.values():
        for item in bucket:
            item.content = {
                **(item.content or {}),
                "outcome": "unknown",
                "reason": "no_rpa_result",
                "reason_label": REASON_LABELS["no_rpa_result"],
            }
            item.status = "unknown"
            item.error_msg = REASON_LABELS["no_rpa_result"]
    await db.flush()
    return settled


async def finalize_event_items(db, job: KaipokeJob, results: list[dict[str, Any]]) -> int:
    """events-outbound の pending 明細を RPA の ``results[]`` で確定させる。

    突合キーは ``external_ref`` (= らく助の staff_event.id)。commit はしない。
    """
    items = await _load_items(db, job.id)
    by_ref: dict[str, KaipokeJobItem] = {}
    for it in items:
        content = it.content or {}
        if content.get("kind") != "event":
            continue
        by_ref[str(content.get("external_id") or "")] = it

    settled = 0
    for result in results or []:
        if not isinstance(result, dict):
            continue
        item = by_ref.get(str(result.get("external_ref") or ""))
        if item is None:
            continue
        raw = str(result.get("outcome") or "")
        outcome = _EVENT_OUTCOME.get(raw, "failed")
        reason = str(result.get("reason") or result.get("error") or "") or None
        reason = stop_reason(reason, str(result.get("error") or ""))
        if outcome == "skipped" and reason is None:
            reason = raw or None
        item.content = {
            **(item.content or {}),
            "outcome": outcome,
            "reason": reason,
            "reason_label": reason_label(reason),
        }
        item.status = outcome
        item.error_msg = reason_label(reason)
        settled += 1

    for item in by_ref.values():
        content = item.content or {}
        if content.get("outcome") != "pending":
            continue
        if content.get("action") == "delete":
            # 削除の行に結果が無い = 古い RPA が deletes を読み飛ばした等。消せたことに
            # しない (控えは「まだ消す」のまま・次の窓にまた出る)。
            item.content = {
                **content,
                "outcome": "skipped",
                "reason": "no_delete_result",
                "reason_label": REASON_LABELS["no_delete_result"],
            }
            item.status = "skipped"
            item.error_msg = REASON_LABELS["no_delete_result"]
            continue
        # 送ったのに結果が返らなかった行 — pending のままにせず「要目視」にする
        # (apply の finalize_apply_items と同じ扱い)。
        item.content = {
            **content,
            "outcome": "unknown",
            "reason": "no_rpa_result",
            "reason_label": REASON_LABELS["no_rpa_result"],
        }
        item.status = "unknown"
        item.error_msg = REASON_LABELS["no_rpa_result"]
    await db.flush()
    return settled
