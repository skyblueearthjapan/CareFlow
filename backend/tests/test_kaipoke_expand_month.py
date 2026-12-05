"""月の展開：月を選ぶ・async で起動・結果 (飛ばした方の一覧) を取る (12/5)。

設計書: docs/plans/kaipoke-expand-month-select-design-2026-12-05.md
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.api.v1 import integrations as integ
from app.core.security import create_access_token, hash_password
from app.models import User
from app.models.kaipoke_job import KaipokeJob
from app.services import kaipoke_client as kc_module
from app.services.kaipoke.expand_month import (
    allowed_expand_months,
    count_users,
    merge_followups,
    trim_expand_result,
)

MONTHS = allowed_expand_months(integ.jst_today())
NEXT = MONTHS[0]


async def _admin(db, email: str = "expand-month@example.com") -> User:
    user = User(email=email, password_hash=hash_password("x"), role="admin")
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=user.id, role=user.role, staff_id=user.staff_id)
    return {"Authorization": f"Bearer {token}"}


class Stub:
    def __init__(self) -> None:
        self.responses: dict[str, Any] = {}
        self.errors: dict[str, Exception] = {}
        self.calls: list[tuple[str, Any]] = []

    async def aclose(self) -> None:  # pragma: no cover
        pass

    def _dispatch(self, name: str, payload: Any) -> dict[str, Any]:
        self.calls.append((name, payload))
        if name in self.errors:
            raise self.errors[name]
        return self.responses.get(name, {})

    async def expand(self, payload: dict[str, Any], *, timeout: float | None = None):
        return self._dispatch("expand", payload)

    async def expand_result(self):
        return self._dispatch("expand_result", None)


@pytest.fixture
def stub():
    s = Stub()
    kc_module.set_test_client(s)  # type: ignore[arg-type]
    try:
        yield s
    finally:
        kc_module.set_test_client(None)


USERS = [
    {"index": 1, "name": "山田", "user_id": "101", "status": "success"},
    {"index": 2, "name": "佐藤", "user_id": "102", "status": "exists", "reason": "rows_present"},
    {"index": 3, "name": "鈴木", "user_id": "103", "status": "skipped", "reason": "no_pattern"},
]


# --- 純粋な部品 ---------------------------------------------------------------


def test_allowed_months_are_next_to_plus_three() -> None:
    assert allowed_expand_months(date(2026, 12, 5)) == ["2027-01", "2027-02", "2027-03"]
    assert allowed_expand_months(date(2026, 10, 31)) == ["2026-11", "2026-12", "2027-01"]


def test_trim_keeps_users_and_counts_not_visited() -> None:
    out = trim_expand_result(
        {
            "success": 1,
            "users": [*USERS, {"index": 4, "name": "x", "status": "error"}],
            "engine": "http",
            "not_visited": ["9", "8"],
            "csv_content": "big",
        }
    )
    assert "csv_content" not in out and out["not_visited_count"] == 2
    assert out["users"][3]["status"] == "failed"  # 知らない status は失敗に寄せる
    assert count_users(out["users"])["exists"] == 1


def test_merge_followups_replaces_by_user_id() -> None:
    merged = merge_followups(
        USERS, [[{"index": 1, "name": "佐藤", "user_id": "102", "status": "overwritten"}]]
    )
    assert [u["status"] for u in merged] == ["success", "overwritten", "skipped"]
    assert merged[1]["index"] == 2


# --- 起動 ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [0, -1, 4])
async def test_expand_refuses_month_out_of_range(client, db, stub, offset) -> None:
    admin = await _admin(db, f"m{offset}@example.com")
    today = integ.jst_today()
    idx = today.year * 12 + today.month - 1 + offset
    month = f"{idx // 12:04d}-{idx % 12 + 1:02d}"
    res = await client.post(
        "/api/v1/integrations/expand", headers=_bearer(admin), json={"month": month}
    )
    assert res.status_code == 422, res.text
    assert "展開できる月" in res.json()["detail"]
    assert stub.calls == []


@pytest.mark.asyncio
async def test_expand_refuses_dry_run(client, db, stub) -> None:
    admin = await _admin(db)
    res = await client.post(
        "/api/v1/integrations/expand",
        headers=_bearer(admin),
        json={"month": NEXT, "dryRun": True},
    )
    assert res.status_code == 422
    assert stub.calls == []


@pytest.mark.asyncio
async def test_expand_sends_async_job_id_mode_and_user_ids(client, db, stub) -> None:
    admin = await _admin(db)
    stub.responses["expand"] = {"success": True, "async": True, "status": "started"}
    res = await client.post(
        "/api/v1/integrations/expand",
        headers=_bearer(admin),
        json={"month": MONTHS[2], "mode": "overwrite", "userIds": ["102"]},
    )
    assert res.status_code == 202, res.text
    job_id = res.json()["jobId"]
    name, body = stub.calls[-1]
    assert name == "expand"
    assert body["async"] is True and body["job_id"] == job_id
    assert body["mode"] == "overwrite" and body["user_ids"] == ["102"]
    assert "dryRun" not in body
    job = await db.scalar(select(KaipokeJob).where(KaipokeJob.id == integ._safe_uuid(job_id)))
    assert job is not None
    assert job.params["async"] is True and job.params["user_ids"] == ["102"]


@pytest.mark.asyncio
async def test_expand_rpa_refusal_is_400_with_reason(client, db, stub) -> None:
    admin = await _admin(db)
    stub.errors["expand"] = kc_module.KaipokeApiError(
        400, {"success": False, "error": "mode_not_supported_by_rpa"}
    )
    res = await client.post(
        "/api/v1/integrations/expand",
        headers=_bearer(admin),
        json={"month": NEXT, "mode": "skip_existing"},
    )
    assert res.status_code == 400
    assert "mode_not_supported_by_rpa" in res.json()["detail"]


@pytest.mark.asyncio
async def test_old_rpa_timeout_keeps_legacy_running(client, db, stub) -> None:
    admin = await _admin(db)
    stub.errors["expand"] = kc_module.KaipokeApiError(504, {"error": "timeout"})
    res = await client.post(
        "/api/v1/integrations/expand", headers=_bearer(admin), json={"month": NEXT}
    )
    assert res.status_code == 202
    job = (await db.scalars(select(KaipokeJob))).all()[-1]
    assert job.status == "running" and not job.params.get("async")


# --- 結果 ---------------------------------------------------------------------


async def _start(client, admin, stub, **extra) -> str:
    stub.responses["expand"] = {"success": True, "async": True, "status": "started"}
    res = await client.post(
        "/api/v1/integrations/expand",
        headers=_bearer(admin),
        json={"month": NEXT, **extra},
    )
    assert res.status_code == 202, res.text
    return res.json()["jobId"]


async def _status(client, admin) -> dict[str, Any]:
    res = await client.get(
        f"/api/v1/integrations/expand-status?month={NEXT}", headers=_bearer(admin)
    )
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.asyncio
async def test_status_settles_completed_result_with_users(client, db, stub) -> None:
    admin = await _admin(db)
    job_id = await _start(client, admin, stub)

    stub.responses["expand_result"] = {"status": "running", "job_id": job_id}
    body = await _status(client, admin)
    assert body["running"] is True and body["jobStatus"] == "running"
    assert body["expanded"] is True

    stub.responses["expand_result"] = {
        "status": "completed",
        "job_id": job_id,
        "result": {"users": USERS, "engine": "http", "mode": "skip_existing", "month": NEXT},
    }
    body = await _status(client, admin)
    assert body["running"] is False and body["jobStatus"] == "completed"
    assert body["engine"] == "http" and body["mode"] == "skip_existing"
    assert body["counts"]["success"] == 1 and body["counts"]["exists"] == 1
    assert body["counts"]["skipped"] == 1
    assert body["users"][1] == {
        "index": 2,
        "name": "佐藤",
        "userId": "102",
        "status": "exists",
        "reason": "rows_present",
        "message": None,
    }

    # 決着した後は RPA に聞かない
    n = len(stub.calls)
    await _status(client, admin)
    assert len(stub.calls) == n


@pytest.mark.asyncio
async def test_status_settles_failed(client, db, stub) -> None:
    admin = await _admin(db)
    job_id = await _start(client, admin, stub)
    stub.responses["expand_result"] = {"status": "failed", "job_id": job_id, "error": "ログイン"}
    body = await _status(client, admin)
    assert body["jobStatus"] == "failed" and body["error"] == "ログイン"
    assert body["expanded"] is False


@pytest.mark.asyncio
async def test_status_other_job_id_closes_as_unknown_after_grace(client, db, stub) -> None:
    admin = await _admin(db)
    job_id = await _start(client, admin, stub)
    stub.responses["expand_result"] = {"status": "no_result", "job_id": None}
    body = await _status(client, admin)
    assert body["running"] is True  # 起動したばかりは待つ

    job = await db.scalar(select(KaipokeJob).where(KaipokeJob.id == integ._safe_uuid(job_id)))
    assert job is not None
    job.started_at = datetime.now(UTC) - timedelta(minutes=5)
    await db.commit()
    body = await _status(client, admin)
    assert body["running"] is False and body["resultUnknown"] is True


@pytest.mark.asyncio
async def test_status_old_rpa_404_does_nothing(client, db, stub) -> None:
    admin = await _admin(db)
    await _start(client, admin, stub)
    stub.errors["expand_result"] = kc_module.KaipokeApiError(404, {})
    body = await _status(client, admin)
    assert body["running"] is True


@pytest.mark.asyncio
async def test_per_user_overwrite_is_merged_and_not_counted_as_month_expand(
    client, db, stub
) -> None:
    admin = await _admin(db)
    main_id = await _start(client, admin, stub)
    stub.responses["expand_result"] = {
        "status": "completed",
        "job_id": main_id,
        "result": {"users": USERS, "engine": "http", "mode": "skip_existing"},
    }
    await _status(client, admin)

    one_id = await _start(client, admin, stub, mode="overwrite", userIds=["102"])
    stub.responses["expand_result"] = {"status": "running", "job_id": one_id}
    body = await _status(client, admin)
    assert body["runningUserIds"] == ["102"] and body["running"] is True
    assert body["jobStatus"] == "completed"

    stub.responses["expand_result"] = {
        "status": "completed",
        "job_id": one_id,
        "result": {
            "users": [{"index": 1, "name": "佐藤", "user_id": "102", "status": "overwritten"}],
            "engine": "http",
            "mode": "overwrite",
        },
    }
    body = await _status(client, admin)
    assert body["running"] is False
    assert body["users"][1]["status"] == "overwritten" and body["users"][1]["index"] == 2
    assert body["counts"]["exists"] == 0 and body["counts"]["overwritten"] == 1
    assert body["mode"] == "skip_existing"  # 月全体のジョブの mode


@pytest.mark.asyncio
async def test_only_per_user_jobs_do_not_mark_month_expanded(client, db, stub) -> None:
    admin = await _admin(db)
    await _start(client, admin, stub, mode="overwrite", userIds=["102"])
    stub.responses["expand_result"] = {"status": "running", "job_id": "other"}
    body = await _status(client, admin)
    assert body["expanded"] is False and body["jobStatus"] is None


@pytest.mark.asyncio
async def test_reconcile_does_not_close_fresh_async_expand(db) -> None:
    job = KaipokeJob(
        job_type="fetch",
        week_start=date(2027, 1, 1),
        params={"op": "expand", "month": NEXT, "async": True},
        status="running",
        started_at=datetime.now(UTC),
    )
    db.add(job)
    await db.commit()
    out = await integ._reconcile_latest_job(db, kaipoke_idle=True, result_payload=None)
    assert out is not None and out.status == "running"
