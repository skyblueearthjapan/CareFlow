"""「今日の同期」の ORM モデル (migration 0111).

正典: ``docs/plans/kaipoke-daily-sync-design-2026-12-05.md`` §4・§5・§6・§7-3。

* ``kaipoke_sync_base_rows``: 予定の基準 (訪問ごとに、らく助の指紋と結んだカイポケの行)。
* ``kaipoke_sync_event_base``: イベントの基準 (``external_id``・``staff_event_id``・指紋)。
* ``kaipoke_sync_settings``: 月ごとの同期の始まりと、実績の同期を始めた日。
* ``kaipoke_daily_sync_runs``: 読んだ・押した回ごとの記録。``kind`` = 流れ (12/5 PO: 画面を流れごとに分けた)。
* ``kaipoke_daily_sync_items``: 行ごとの一覧・向き・印・結果・戻すための行の中身。
* ``kaipoke_actual_sent``: 実績の送った値の控え (月の実績の画面が「今日の同期で送った」と出す)。

``visit_id``・``staff_event_id`` に外部キーを張らない: 置換の取り込みや写しからの戻しで
訪問が作り直され、イベントは取り込みで本当に消える。消えた番号は「なぜ向き不明か」の
手がかりなので、SET NULL で失わないよう番号をそのまま持つ (§4-4)。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.models.pending_request import JSONBish

#: 基準をそろえたできごと (月の始まり・今日の同期・今の画面・行ごとの戻し・結び直し)。
SYNCED_BY: tuple[str, ...] = ("month_start", "daily_sync", "screen", "revert", "relink")
#: 設定の種類 (月の同期の始まり／実績の同期を始めた日)。
SETTING_KINDS: tuple[str, ...] = ("plan_month", "actual_start")
#: 流れの種類 (カイポケの予定・イベント → らく助／らく助の予定 → カイポケ／QR の実績 → カイポケ)。
FLOW_KINDS: tuple[str, ...] = ("plan_import", "plan_send", "actual_send")
RUN_STATUSES: tuple[str, ...] = ("reading", "ready", "running", "done", "failed", "stopped")
#: 一覧 (A=plan_in・B=plan_out・C=actual_out・E=event・両方で変えた=conflict・向き不明=unknown・
#: 人が見る=review・退出待ち=exit_wait・触れない (打刻済み・開始済み)=untouchable)。
LIST_KINDS: tuple[str, ...] = (
    "plan_in",
    "plan_out",
    "actual_out",
    "event",
    "conflict",
    "unknown",
    "review",
    "exit_wait",
    "untouchable",
)
TARGET_TYPES: tuple[str, ...] = ("visit", "event", "actual")
#: in = ⇩ らく助へ / out = ⇧ カイポケへ。
DIRECTIONS: tuple[str, ...] = ("in", "out")
#: 行の結果 (待ち・済み・失敗・書いたか分からない・試していない・止めた)。
ITEM_RESULTS: tuple[str, ...] = ("pending", "done", "failed", "unknown", "not_tried", "stopped")
ITEM_STATES: tuple[str, ...] = ("open", "applied", "reverted", "held")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _office_fk() -> Any:
    return mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("offices.id", ondelete="CASCADE"), nullable=False
    )


def _user_fk() -> Any:
    return mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


def _job_fk() -> Any:
    return mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("kaipoke_jobs.id", ondelete="SET NULL"), nullable=True
    )


def _pk() -> Any:
    return mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class KaipokeSyncBaseRow(Base, TimestampMixin):
    """予定の基準 (kaipoke_sync_base_rows)。1 訪問 1 行 (``visit_id`` は部分 UNIQUE)。"""

    __tablename__ = "kaipoke_sync_base_rows"

    id: Mapped[uuid.UUID] = _pk()
    office_id: Mapped[uuid.UUID] = _office_fk()
    # 基準を始めた月の 1 日。
    month_start: Mapped[date] = mapped_column(Date, nullable=False)
    visit_date: Mapped[date] = mapped_column(Date, nullable=False)
    # NULL = カイポケの行だけ (らく助の訪問と結べていない・向き不明)。
    visit_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    local_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 指紋のもとの値 (詳しく見る「前（基準）」に出す・結び直しの手がかり)。
    local_values: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    kaipoke_row: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    kaipoke_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    synced_by: Mapped[str] = mapped_column(String(16), nullable=False)
    # 行ごとに戻した「らく助の未送信」の印 (次の日は B に出す・§4-3)。
    local_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # 映せない違い (§5-5): この指紋のカイポケの行は、中身が変わるまで A に出さない。
    held_kaipoke_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    held_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        CheckConstraint(f"synced_by IN ({_in(SYNCED_BY)})", name="synced_by"),
        Index(
            "uq_kaipoke_sync_base_rows_visit_id",
            "visit_id",
            unique=True,
            postgresql_where=text("visit_id IS NOT NULL"),
            sqlite_where=text("visit_id IS NOT NULL"),
        ),
        Index("ix_kaipoke_sync_base_rows_office_date", "office_id", "visit_date"),
    )


class KaipokeSyncEventBase(Base, TimestampMixin):
    """イベントの基準 (kaipoke_sync_event_base)。"""

    __tablename__ = "kaipoke_sync_event_base"

    id: Mapped[uuid.UUID] = _pk()
    office_id: Mapped[uuid.UUID] = _office_fk()
    month_start: Mapped[date] = mapped_column(Date, nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    # カイポケの外部の番号 "{業務ID}:{職員内部ID}:{YYYY-MM-DD}" (staff_events.external_id と同じ形)。
    external_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    staff_event_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_values: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    synced_by: Mapped[str] = mapped_column(String(16), nullable=False)
    local_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    __table_args__ = (
        CheckConstraint(f"synced_by IN ({_in(SYNCED_BY)})", name="synced_by"),
        Index(
            "uq_kaipoke_sync_event_base_staff_event_id",
            "staff_event_id",
            unique=True,
            postgresql_where=text("staff_event_id IS NOT NULL"),
            sqlite_where=text("staff_event_id IS NOT NULL"),
        ),
        Index("ix_kaipoke_sync_event_base_external_id", "external_id"),
        Index("ix_kaipoke_sync_event_base_office_date", "office_id", "event_date"),
    )


class KaipokeSyncSetting(Base, TimestampMixin):
    """月の同期の始まり (``plan_month``・月の 1 日) と実績の同期を始めた日 (``actual_start``)。"""

    __tablename__ = "kaipoke_sync_settings"

    id: Mapped[uuid.UUID] = _pk()
    office_id: Mapped[uuid.UUID] = _office_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(SETTING_KINDS)})", name="kind"),
        UniqueConstraint(
            "office_id",
            "kind",
            "effective_date",
            name="uq_kaipoke_sync_settings_office_kind_date",
        ),
    )


class KaipokeDailySyncRun(Base, TimestampMixin):
    """読んだ・押した回ごとの記録 (kaipoke_daily_sync_runs)。流れ (``kind``) ごとに数える。

    読む・押すたびに 1 行作る (同じ日・同じ流れに何行あってもよい・UNIQUE なし)。
    """

    __tablename__ = "kaipoke_daily_sync_runs"

    id: Mapped[uuid.UUID] = _pk()
    office_id: Mapped[uuid.UUID] = _office_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # JST の日付。
    sync_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="reading", server_default="reading"
    )
    read_job_id: Mapped[uuid.UUID | None] = _job_fk()
    run_job_id: Mapped[uuid.UUID | None] = _job_fk()
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    read_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    run_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    list_counts: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    unchecked_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    direction_changed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # 今どの段か (§6-2 の段の名前)。
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stage_results: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    # 段 5・7 の RPA の job_id (途中で止まったときに結果を読みに行く・§6-5)。
    rpa_job_ids: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    compare_result: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)

    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(FLOW_KINDS)})", name="kind"),
        CheckConstraint(f"status IN ({_in(RUN_STATUSES)})", name="status"),
        Index("ix_kaipoke_daily_sync_runs_office_kind_date", "office_id", "kind", "sync_date"),
    )


class KaipokeDailySyncItem(Base, TimestampMixin):
    """行ごと (kaipoke_daily_sync_items)。"""

    __tablename__ = "kaipoke_daily_sync_items"

    id: Mapped[uuid.UUID] = _pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kaipoke_daily_sync_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    office_id: Mapped[uuid.UUID] = _office_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    list_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target_type: Mapped[str] = mapped_column(String(8), nullable=False)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    visit_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    staff_event_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # NULL = 向きなし (向き不明で人がまだ選んでいない)。
    direction: Mapped[str | None] = mapped_column(String(8), nullable=True)
    checked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    skipped_yesterday: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    before_values: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    after_values: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    # 上書きしたカイポケの値 (実績の手直しなど)。
    overwritten_values: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    # 戻すための行の中身 (イベントは id を含む全部の列・§5-6)。
    restore_row: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    base_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kaipoke_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    local_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_by_user_id: Mapped[uuid.UUID | None] = _user_fk()

    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(FLOW_KINDS)})", name="kind"),
        CheckConstraint(f"list_kind IN ({_in(LIST_KINDS)})", name="list_kind"),
        CheckConstraint(f"target_type IN ({_in(TARGET_TYPES)})", name="target_type"),
        CheckConstraint(f"direction IS NULL OR direction IN ({_in(DIRECTIONS)})", name="direction"),
        CheckConstraint(f"result IS NULL OR result IN ({_in(ITEM_RESULTS)})", name="result"),
        CheckConstraint(f"state IN ({_in(ITEM_STATES)})", name="state"),
        Index("ix_kaipoke_daily_sync_items_run_kind", "run_id", "kind"),
        Index("ix_kaipoke_daily_sync_items_visit_id", "visit_id"),
        Index("ix_kaipoke_daily_sync_items_office_date", "office_id", "target_date"),
    )


class KaipokeActualSent(Base, TimestampMixin):
    """実績の送った値の控え (kaipoke_actual_sent)。"""

    __tablename__ = "kaipoke_actual_sent"

    id: Mapped[uuid.UUID] = _pk()
    office_id: Mapped[uuid.UUID] = _office_fk()
    visit_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    visit_date: Mapped[date] = mapped_column(Date, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kaipoke_daily_sync_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kaipoke_daily_sync_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    # 前のカイポケの値 (実績・記録書Ⅱ)。
    kaipoke_before: Mapped[dict | None] = mapped_column(JSONBish, nullable=True)
    sent_values: Mapped[dict] = mapped_column(JSONBish, nullable=False, default=dict)
    # 使った決まり (例: 30 分未満は到着＋35 分)。
    rule: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(f"result IN ({_in(ITEM_RESULTS)})", name="result"),
        Index("ix_kaipoke_actual_sent_visit_id", "visit_id"),
        Index("ix_kaipoke_actual_sent_office_date", "office_id", "visit_date"),
    )
