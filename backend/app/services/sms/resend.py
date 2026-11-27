"""届かなかったお知らせを、もう一度送る (golive 設計 §3-2 B・PO 2026-11-27).

記録の画面の「届かなかった」1 通から、いまの送り先といまの予定で作り直して送る。

* 対象: 届かなかった (``failed``)・分からない (``unknown``)・送る前に時間が過ぎた (``expired``)・
  送る前に連絡先が変わった (``contact_changed``) の 1 通。
* 週のお知らせは同じ週の一覧 (:func:`build_week_preview`) から、宛てた方の行を選ぶ
  (まとめた 1 通なら同じ方々の行)。一覧に行が無くなった方 (これからの訪問が無い・稼働中で
  ない) は飛ばし、残った方だけで作り直す (残りが 1 名なら、ふつうの 1 名の文面)。
* 変更のお知らせは、いまのお知らせ待ちから選ぶ。受け付けられた後に届かなかった版は、
  「お伝えした内容」がその版に替わっていてお知らせ待ちに出ないので、その版の中身
  (版の記録の ``visits``) と、その前にお伝えした版の中身の違いで作り直す (送り先はいまの番号)。
  その版の後に予定がまた変わっていたら、古い文面は送らない (変更のお知らせ・週のお知らせへ)。
* 守り: その方に、この 1 通より後に作った同じ種類・同じ週のお知らせが届いている
  (受け付けられた・届いた) なら送らない。送っている途中の 1 通があっても送らない
  (二度押しの 2 回目はここで 409 になる)。見た内容の印 (token) が合わなければ 409。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.patient import Patient
from app.models.sms import PatientNoticeEvent, PatientWeekNotice, SmsMessage
from app.services.sms import changes as sms_changes
from app.services.sms import composer
from app.services.sms.notices import (
    CONFLICT_MESSAGE,
    IN_FLIGHT_STATUSES,
    JST,
    REASON_LABEL,
    STALE_MESSAGE,
    Destination,
    PreviewRow,
    SmsNoticeError,
    WeekPreview,
    _week_slots,
    aware,
    build_week_preview,
    create_week_batch,
    group_member_messages,
    is_upcoming,
    message_members,
    not_group_message,
    select_rows_to_send,
)

#: もう一度送れる「送っていない」理由。
RESENDABLE_SKIP_REASONS: Final = frozenset({"expired", "contact_changed"})
#: 「届いた」とみなす状態 (この後に作った 1 通がこれなら、もう一度は送らない)。
TOLD_STATUSES: Final = ("accepted", "delivered")

NOT_RESENDABLE_MESSAGE: Final = "このお知らせは、もう一度送る対象ではありません"
NEWER_TOLD_MESSAGE: Final = (
    "この方には、あとで送ったお知らせが届いています。もう一度送る必要はありません"
)
NO_WEEK_VISITS_MESSAGE: Final = (
    "この週に、これからの訪問がありません。もう一度送るお知らせはありません"
)
NO_WEEK_VISITS_GROUP_MESSAGE: Final = (
    "宛てた方々のどなたにも、この週のこれからの訪問がありません。もう一度送るお知らせはありません"
)
INACTIVE_MESSAGE: Final = "この方は、いま稼働中ではありません。もう一度送るお知らせはありません"
INACTIVE_GROUP_MESSAGE: Final = (
    "宛てた方々は、いま稼働中でないか、この週のこれからの訪問がありません。"
    "もう一度送るお知らせはありません"
)
NO_CHANGE_MESSAGE: Final = "いまお伝えする変更はありません（お伝え済みか、予定が元に戻っています）"
CHANGED_AGAIN_MESSAGE: Final = (
    "このお知らせの後に、予定がまた変わりました。前の文面は送りません。"
    "［変更のお知らせ］か［週のお知らせ］から、いまの予定でお知らせしてください"
)
CHANGE_PASSED_MESSAGE: Final = (
    "このお知らせでお伝えする変更は、もう過ぎています。もう一度送るお知らせはありません"
)
NO_BASIS_MESSAGE: Final = (
    "このお知らせの元になった内容の記録が見つかりません。お電話でお伝えください"
)


def resendable(msg: SmsMessage) -> bool:
    """記録の画面で［もう一度送る］を出す 1 通か."""
    if msg.status in ("failed", "unknown"):
        return True
    return msg.status == "skipped" and (msg.skip_reason or "") in RESENDABLE_SKIP_REASONS


@dataclass
class ResendItem:
    """もう一度送る 1 行 (1 名か、同じ番号の方々)."""

    patient_ids: list[uuid.UUID]
    patient_name: str
    body: str
    destinations: list[Destination]
    char_count: int
    segments_est: int
    token: str

    @property
    def message_count(self) -> int:
        return len(self.destinations)

    @property
    def est_yen(self) -> int:
        return self.segments_est * composer.YEN_PER_SEGMENT * self.message_count


@dataclass
class ResendPlan:
    message: SmsMessage
    items: list[ResendItem] = field(default_factory=list)
    preview: WeekPreview | None = None
    rows: list[PreviewRow] = field(default_factory=list)
    views: list[sms_changes.PendingView] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return self.message.kind

    @property
    def week_start(self) -> date:
        return self.message.week_start

    @property
    def message_count(self) -> int:
        return sum(i.message_count for i in self.items)


async def _guard_newer(db: AsyncSession, msg: SmsMessage, members: list[uuid.UUID]) -> None:
    """この 1 通より後に作った、同じ種類・同じ週のお知らせを見る (届いた・送っている途中なら 409)."""
    created = aware(msg.created_at)
    same = (SmsMessage.kind == msg.kind, SmsMessage.week_start == msg.week_start)
    later: list[SmsMessage] = list(
        (
            await db.scalars(
                select(SmsMessage).where(
                    SmsMessage.patient_id.in_(members), not_group_message(), *same
                )
            )
        ).all()
    )
    later += [m for _, _, m in await group_member_messages(db, members, *same)]
    for m in later:
        if m.id == msg.id:
            continue
        if m.status in IN_FLIGHT_STATUSES:
            raise SmsNoticeError(409, CONFLICT_MESSAGE)
        at = aware(m.created_at)
        if created is not None and at is not None and at >= created and m.status in TOLD_STATUSES:
            raise SmsNoticeError(409, NEWER_TOLD_MESSAGE)


def _not_sendable(reason: str | None) -> SmsNoticeError:
    label = REASON_LABEL.get(reason or "", reason or "")
    return SmsNoticeError(422, f"いまは SMS で送れません（{label}）。お電話でお伝えください")


async def _nobody_left_message(db: AsyncSession, members: list[uuid.UUID]) -> str:
    """宛てた方のだれも一覧に残っていないときの理由 (稼働中でない・訪問が無い)."""
    patients = [await db.get(Patient, pid) for pid in members]
    inactive = [
        p for p in patients if p is None or p.deleted_at is not None or p.status != "active"
    ]
    if len(members) == 1:
        return INACTIVE_MESSAGE if inactive else NO_WEEK_VISITS_MESSAGE
    return INACTIVE_GROUP_MESSAGE if inactive else NO_WEEK_VISITS_GROUP_MESSAGE


async def _told_but_undelivered(
    db: AsyncSession, msg: SmsMessage, members: list[uuid.UUID]
) -> PatientWeekNotice | None:
    """受け付けられた後に届かなかった変更のお知らせなら、その方の週の行を返す.

    受け付けられた時点で「お伝えした内容」がこの 1 通の版に替わっている
    (``told_version`` がこの版) ので、お知らせ待ちには出ない。
    """
    if msg.kind != "change" or msg.status not in ("failed", "unknown") or len(members) != 1:
        return None
    notice = await db.scalar(
        select(PatientWeekNotice).where(
            PatientWeekNotice.patient_id == members[0],
            PatientWeekNotice.week_start == msg.week_start,
        )
    )
    if notice is None or notice.told_version != msg.notice_version:
        return None
    return notice


async def _undelivered_change(
    db: AsyncSession, msg: SmsMessage, notice: PatientWeekNotice, now: datetime
) -> sms_changes.PendingChange:
    """届かなかった版の中身で、変更のお知らせを作り直す (送り先はいまの番号で後から選ぶ).

    変更 = その前にお伝えした版の中身 → 届かなかった版の中身 (まだ始まっていない訪問だけ)。
    いまの予定がその版の中身と違う (後でまた変わった) なら、古い文面は送らず 422。
    """
    version = msg.notice_version
    sent = await db.scalar(
        select(PatientNoticeEvent).where(
            PatientNoticeEvent.notice_id == notice.id, PatientNoticeEvent.version == version
        )
    )
    prev = await db.scalar(
        select(PatientNoticeEvent)
        .where(
            PatientNoticeEvent.notice_id == notice.id,
            PatientNoticeEvent.version < version,
            PatientNoticeEvent.told_at.is_not(None),
        )
        .order_by(PatientNoticeEvent.version.desc())
        .limit(1)
    )
    patient = await db.get(Patient, notice.patient_id)
    if sent is None or prev is None or patient is None:
        raise SmsNoticeError(422, NO_BASIS_MESSAGE)
    sent_slots = composer.unique_slots(
        s for s in composer.slots_from_json(sent.visits) if is_upcoming(s, now)
    )
    current = (await _week_slots(db, notice.week_start, now)).get(notice.patient_id, [])
    if composer.unique_slots(current) != sent_slots:
        raise SmsNoticeError(422, CHANGED_AGAIN_MESSAGE)
    told_before = [s for s in composer.slots_from_json(prev.visits) if is_upcoming(s, now)]
    changes = sms_changes.diff_slots(told_before, sent_slots)
    if not changes:
        raise SmsNoticeError(422, CHANGE_PASSED_MESSAGE)
    return sms_changes.PendingChange(
        notice=notice,
        patient=patient,
        changes=changes,
        current=sent_slots,
        urgent=sms_changes.is_urgent(changes, now.astimezone(JST).date()),
        signature=sms_changes.signature_of(changes),
        version_seen=notice.version,
        told_version_seen=notice.told_version,
    )


async def plan_resend(db: AsyncSession, message_id: uuid.UUID, now: datetime) -> ResendPlan:
    """もう一度送る中身 (いまの送り先・いまの予定で作り直す)。送れなければ 4xx."""
    msg = await db.get(SmsMessage, message_id)
    if msg is None:
        raise SmsNoticeError(404, "お知らせが見つかりません")
    if not resendable(msg):
        raise SmsNoticeError(409, NOT_RESENDABLE_MESSAGE)
    members = list(dict.fromkeys(pid for pid, _ in await message_members(db, msg)))
    if not members:
        raise SmsNoticeError(422, "このお知らせの患者様が見つかりません")
    await _guard_newer(db, msg, members)
    plan = ResendPlan(message=msg)

    if msg.kind == "week":
        pv = await build_week_preview(db, msg.week_start, now)
        plan.preview = pv
        found = False
        for pid in members:
            row = next((r for r in pv.rows if pid in r.patient_ids), None)
            if row is None:
                # 一覧に行が無い (これからの訪問が無い・稼働中でない) 方は飛ばし、
                # 残った方だけの行 (一覧が作り直した文面) で送る。
                continue
            found = True
            if not row.sendable:
                raise _not_sendable(row.reason)
            if row.state == "sending":
                raise SmsNoticeError(409, CONFLICT_MESSAGE)
            if all(r is not row for r in plan.rows):
                plan.rows.append(row)
        if not found:
            raise SmsNoticeError(422, await _nobody_left_message(db, members))
        plan.items = [
            ResendItem(
                patient_ids=r.patient_ids,
                patient_name=r.patient_name,
                body=r.body,
                destinations=list(r.destinations),
                char_count=r.char_count,
                segments_est=r.segments_est,
                token=r.token,
            )
            for r in plan.rows
        ]
        return plan

    keys = {(pid, msg.week_start) for pid in members}
    told_again = await _told_but_undelivered(db, msg, members)
    if told_again is not None:
        pendings = [await _undelivered_change(db, msg, told_again, now)]
    else:
        pendings = [p for p in await sms_changes.compute_pending(db, now) if p.key in keys]
    if not pendings:
        raise SmsNoticeError(422, NO_CHANGE_MESSAGE)
    views = await sms_changes.build_pending_views(db, pendings, now)
    for v in views:
        if not v.sendable:
            raise _not_sendable(v.reason)
    plan.views = views
    plan.items = [
        ResendItem(
            patient_ids=[v.pending.notice.patient_id],
            patient_name=v.pending.patient.name,
            body=v.body,
            destinations=list(v.destinations),
            char_count=v.char_count,
            segments_est=v.segments_est,
            token=v.token or "",
        )
        for v in views
    ]
    return plan


@dataclass
class ResendResult:
    batch_id: uuid.UUID
    patient_count: int
    message_count: int
    segments_est_total: int


async def execute_resend(
    db: AsyncSession,
    *,
    message_id: uuid.UUID,
    tokens: dict[uuid.UUID, str],
    expected_count: int,
    user_id: uuid.UUID | None,
    now: datetime,
) -> ResendResult:
    """もう一度送る (batch と 1 通ずつの行を作る・commit しない)。見た内容と違えば 409."""
    plan = await plan_resend(db, message_id, now)
    if plan.message_count != expected_count:
        raise SmsNoticeError(
            409,
            f"送る件数が変わりました（確認 {expected_count} 件・いま {plan.message_count} 件）。"
            "開き直してください",
        )
    if plan.kind == "week":
        assert plan.preview is not None
        ids = [pid for r in plan.rows for pid in r.patient_ids]
        rows = select_rows_to_send(plan.preview, ids, tokens, resend=True)
        res = await create_week_batch(db, preview=plan.preview, rows=rows, user_id=user_id, now=now)
        return ResendResult(
            batch_id=res.batch.id,
            patient_count=res.patient_count,
            message_count=res.message_count,
            segments_est_total=res.segments_est_total,
        )
    wanted: dict[tuple[uuid.UUID, date], str] = {}
    for v in plan.views:
        token = tokens.get(v.pending.notice.patient_id)
        if token is None:
            raise SmsNoticeError(409, STALE_MESSAGE)
        wanted[v.pending.key] = token
    views = sms_changes.pick_views_to_send(plan.views, wanted)
    cres = await sms_changes.create_change_batch(db, views=views, user_id=user_id, now=now)
    return ResendResult(
        batch_id=cres.batch.id,
        patient_count=cres.batch.patient_count,
        message_count=cres.batch.message_count,
        segments_est_total=cres.batch.segments_est_total,
    )
