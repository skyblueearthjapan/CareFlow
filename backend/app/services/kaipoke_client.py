"""Async HTTP client wrapper for the existing kaipoke-api (Flask + Playwright).

Phase 5-1 Wave 4-A — wraps `https://kaipoke-api.net/api/*` so the FastAPI
relay layer can call expand/export/diff/apply/status/stop without leaking
Bearer tokens or raw httpx calls into the route handlers.

Behaviour:
  * Bearer token (env `KAIPOKE_API_TOKEN`) auto-attached.
  * 30 second timeout, single retry on 5xx.
  * 409 Conflict (kaipoke "busy") raised as `KaipokeBusyError`.
  * Other non-2xx raised as `KaipokeApiError(status, body)`.
  * ``error_code == "human_check"`` (カイポケの「人の確認」の画面で止まっている) は、やり直さずに
    `KaipokeHumanCheckError`。結果を読む GET (``*/result``) だけは投げず、``status: "error"`` と
    日本語の理由にそろえて返す (ポーリング側は例外を「つながらない」と見て待ち続けるため)。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_BASE_URL = "https://kaipoke-api.net"


class KaipokeApiError(RuntimeError):
    """Raised when kaipoke-api returns a non-2xx HTTP status (other than 409)."""

    def __init__(self, status_code: int, body: Any, *, message: str | None = None) -> None:
        super().__init__(message or f"kaipoke-api error {status_code}")
        self.status_code = status_code
        self.body = body


class KaipokeBusyError(KaipokeApiError):
    """Raised on HTTP 409 — kaipoke worker already running another job."""

    def __init__(self, body: Any) -> None:
        super().__init__(409, body, message="kaipoke-api is busy (409)")


#: 確認を通してつなぐ操作の待ち (秒)。RPA は 1 回の写し・操作を 30 秒まで待つので、少し長くする
#: (先に切ると、渡った操作を「渡せませんでした」と出して 2 回押させてしまう)。
_ASSIST_TIMEOUT = 35.0

#: RPA が「人の確認」の画面で止まっているときの ``error_code``。
HUMAN_CHECK_CODE = "human_check"
#: 画面とジョブの失敗理由に出す文 (RPA が理由を返さなかったとき)。
HUMAN_CHECK_MESSAGE = (
    "カイポケの確認画面が出たため、連携を止めています。"
    "カイポケの確認が済むまで、読み込みと送信はできません"
)


class KaipokeHumanCheckError(KaipokeApiError):
    """RPA がカイポケの「人の確認」の画面で止まっている。``str(exc)`` はそのまま画面に出せる。"""

    def __init__(self, body: Any = None) -> None:
        reason = human_check_reason(body) or HUMAN_CHECK_MESSAGE
        super().__init__(
            503, body or {"error_code": HUMAN_CHECK_CODE, "error": reason}, message=reason
        )


def human_check_reason(body: Any) -> str | None:
    """応答の最上位か ``result`` が確認画面の停止なら日本語の理由、違えば None。"""
    if not isinstance(body, Mapping):
        return None
    parts = [p for p in (body, body.get("result")) if isinstance(p, Mapping)]
    if not any(p.get("error_code") == HUMAN_CHECK_CODE for p in parts):
        return None
    # 理由は最上位か result にある (月の実績の result の "error" は件数なので読まない)。
    for part in parts:
        reason = part.get("error")
        if isinstance(reason, str) and reason.strip():
            return reason
    return HUMAN_CHECK_MESSAGE


class KaipokeClient:
    """Thin async wrapper around the kaipoke-api endpoints we relay."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = (base_url or os.getenv("KAIPOKE_API_BASE_URL") or DEFAULT_BASE_URL).rstrip(
            "/"
        )
        self._token = token if token is not None else os.getenv("KAIPOKE_API_TOKEN", "")
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> KaipokeClient:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.aclose()

    # --- Public surface ---------------------------------------------------

    async def status(self) -> dict[str, Any]:
        return await self._request("GET", "/api/status")

    async def expand(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        # /api/expand は同期で 15-20 分ブロックする。呼び出し側は短い timeout を
        # 渡し、Timeout(504) を「起動した」とみなす (kaipoke 側は走り続ける)。
        return await self._request("POST", "/api/expand", json=payload, timeout=timeout)

    async def expand_result(self) -> dict[str, Any]:
        """Poll the (single-slot) expand result (async:true で起動したとき・12/5)。

        Returns {status: running|completed|failed|no_result, job_id?, month?, result?, error?}.
        古い RPA (async を知らない) は 404 (``KaipokeApiError``)。
        """
        return await self._request("GET", "/api/expand/result")

    async def export(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        # 同期 export (async:false) は ~50s ブロックするため、呼び出し側で
        # timeout を延長できるようにする (既定 30s では足りない)。
        return await self._request("POST", "/api/export", json=payload, timeout=timeout)

    async def diff(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/diff", json=payload)

    async def individual_tasks(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """個別業務(イベント)取得 (read-only)。

        職員スケジュール画面(週間)の btnIndividual 行を返す。
        同期モード (~60-90s ブロック) は呼び出し側で timeout を延長すること。
        payload に async:true + job_id を渡すと即応答し、結果は
        individual_tasks_result() でポーリング取得する。
        """
        return await self._request("POST", "/api/individual-tasks", json=payload, timeout=timeout)

    async def individual_tasks_result(self) -> dict[str, Any]:
        """Poll the (single-slot) individual-tasks result.

        Returns {status: running|completed|error|no_result, job_id?, result?, error?}.
        job_id は async 起動時に渡した相関IDのエコーバック — 呼び出し側で一致を
        検証し、RPA 再起動や別ジョブの結果の取り違えを検知する。
        """
        return await self._request("GET", "/api/individual-tasks/result")

    async def individual_tasks_apply(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """個別業務(イベント)書き込み (Phase 3・らく助→カイポケ)。

        payload.items を職員スケジュールへ新規登録する (重複は RPA 側で skip)。
        async:true + job_id で即応答し、結果は individual_tasks_apply_result() で
        ポーリング取得する。
        """
        return await self._request(
            "POST", "/api/individual-tasks-apply", json=payload, timeout=timeout
        )

    async def individual_tasks_apply_result(self) -> dict[str, Any]:
        """Poll the (single-slot) individual-tasks-apply result (書き込み側)。"""
        return await self._request("GET", "/api/individual-tasks-apply/result")

    async def login_test(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """接続テスト (C-1): payload の認証情報で実ログインを1回試す (同期 ~60s)。"""
        return await self._request("POST", "/api/login-test", json=payload, timeout=timeout)

    async def apply(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/apply", json=payload)

    async def actual_time_apply(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """実績側の時刻をその場で書き換える (月の実績・PlaywrightTest1 ACTUAL_TIME_EDIT_SPEC.md)。

        payload: ``{month, dry_run, job_id, headed, items[], credentials}``。常に非同期で
        202 (``{success, async, job_id, total, dry_run}``) を返す。不正な項目は 400
        (``KaipokeApiError``)、別のタスクが実行中なら 409 (``KaipokeBusyError``)。
        結果は ``actual_time_result()`` でポーリングする。
        """
        return await self._request("POST", "/api/actual-time/apply", json=payload, timeout=timeout)

    async def actual_time_result(self) -> dict[str, Any]:
        """Poll the (single-slot) actual-time result.

        Returns {status: running|completed|error|no_result, job_id?, progress?, result?, error?}.
        """
        return await self._request("GET", "/api/actual-time/result")

    async def care_record_time_apply(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """記録書Ⅱの「実際の訪問時間」だけをそろえる (PlaywrightTest1 ACTUAL_TIME_EDIT_SPEC.md)。

        payload: ``{month, dry_run, job_id, headed, items[], credentials}``。items は
        ``{item_id, date, patient, staff1, actual_start, actual_end, old_start, old_end,
        new_start, new_end}``。常に非同期で 202。400 / 409 は ``actual_time_apply`` と同じ。
        結果は ``care_record_time_result()`` でポーリングする。
        """
        return await self._request(
            "POST", "/api/care-record-time/apply", json=payload, timeout=timeout
        )

    async def care_record_time_result(self) -> dict[str, Any]:
        """記録書Ⅱだけの結果 (形は ``actual_time_result`` と同じ)。"""
        return await self._request("GET", "/api/care-record-time/result")

    async def export_result(self) -> dict[str, Any]:
        """Poll the (single-slot) export result.

        Returns {status: running|completed|error|no_result, result?, error?}.
        """
        return await self._request("GET", "/api/export/result")

    async def apply_result(self) -> dict[str, Any]:
        """Poll the (single-slot) apply result incl. live progress.

        Returns {status: running|completed|error|no_result, progress?, result?}.
        """
        return await self._request("GET", "/api/apply/result")

    async def logs(self, tail: int = 200) -> dict[str, Any]:
        """Tail the kaipoke ring-buffer log (`{ok, lines[], total}`)."""
        return await self._request("GET", f"/api/kaipoke/logs?tail={int(tail)}")

    async def stop(self) -> dict[str, Any]:
        """Request a graceful emergency stop.

        kaipoke-api is single-slot: `/api/stop` takes no job id and halts the
        one running Playwright task after its current record completes.
        """
        return await self._request("POST", "/api/stop")

    async def clear_human_check(self) -> dict[str, Any]:
        """確認画面の停止を解く (ログインはしない)。古い RPA は 404 (``KaipokeApiError``)。"""
        return await self._request("POST", "/api/human-check/clear")

    # 確認を通してつなぐ (案 B)。どれもやり直さない (同じ操作が 2 回届かないように)。

    async def assist_start(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """始める。payload はほかの口と同じ ``credentials`` (任意) だけ。"""
        return await self._assist("POST", "/start", payload)

    async def assist_status(self, assist_id: str) -> dict[str, Any]:
        return await self._assist("GET", f"/{assist_id}")

    async def assist_input(self, assist_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        return await self._assist("POST", f"/{assist_id}/input", payload)

    async def assist_cancel(self, assist_id: str) -> dict[str, Any]:
        return await self._assist("POST", f"/{assist_id}/cancel")

    async def assist_frame(self, assist_id: str) -> tuple[bytes, int | None]:
        """確認画面の写し (JPEG) と、その番号。画像でない応答は ``KaipokeApiError``。"""
        resp = await self._send(
            "GET", f"/api/human-check/assist/{assist_id}/frame", timeout=_ASSIST_TIMEOUT
        )
        if resp.status_code >= 400:
            raise KaipokeApiError(resp.status_code, {"error": None})
        if not resp.headers.get("content-type", "").startswith("image/jpeg"):
            raise KaipokeApiError(502, {"error": None}, message="assist frame is not a jpeg")
        seq = resp.headers.get("x-frame-seq", "")
        return resp.content, int(seq) if seq.isascii() and seq.isdigit() else None

    async def _assist(
        self, method: str, path: str, json: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        return await self._request(
            method,
            f"/api/human-check/assist{path}",
            json=json,
            retry=False,
            timeout=_ASSIST_TIMEOUT,
        )

    # --- Internals --------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        """1 回だけ送る。つながらない・返事がないときは ``KaipokeApiError`` (502 / 504)。"""
        url = f"{self._base_url}{path}"
        kwargs: dict[str, Any] = {"json": json, "headers": self._headers()}
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            return await self._client.request(method, url, **kwargs)
        except (httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            # つなぐ段階の時間切れも、要求は RPA に届いていない (読み取りの時間切れとは分ける)。
            raise KaipokeApiError(
                502, {"error": "network", "connect": True}, message=str(exc)
            ) from exc
        except httpx.TimeoutException as exc:
            raise KaipokeApiError(504, {"error": "timeout"}, message=str(exc)) from exc
        except httpx.ConnectError as exc:
            # つながる前の失敗 (要求は RPA に届いていない)。展開は「送っていない」と言える。
            raise KaipokeApiError(
                502, {"error": "network", "connect": True}, message=str(exc)
            ) from exc
        except httpx.RequestError as exc:
            raise KaipokeApiError(502, {"error": "network"}, message=str(exc)) from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        retry: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        resp = await self._send(method, path, json=json, timeout=timeout)
        body: Any
        try:
            body = resp.json() if resp.content else {}
        except ValueError:
            body = {"raw": resp.text}

        human_check = human_check_reason(body) if path != "/api/status" else None
        if human_check is not None:
            if body.get("status") == "completed" or (
                resp.status_code < 400 and body.get("success") is True and "result" in body
            ):
                # 送っている途中で止まった: 済んだ行の結果が入っているので、中身は変えずに渡す。
                # 呼ぶ側は行を取り込んだ後で human_check_reason() を見る。
                return {**body, "error_code": HUMAN_CHECK_CODE}
            if method == "GET":
                # 状態が "failed" の応答 (展開の結果) はそのまま。理由だけ最上位にそろえる。
                state = "failed" if body.get("status") == "failed" else "error"
                return {
                    **body,
                    "status": state,
                    "error_code": HUMAN_CHECK_CODE,
                    "error": human_check,
                }
            raise KaipokeHumanCheckError(body)

        if resp.status_code >= 500 and retry:
            # Single retry with brief backoff on 5xx.
            await asyncio.sleep(0.25)
            return await self._request(method, path, json=json, retry=False, timeout=timeout)

        if resp.status_code == 409:
            raise KaipokeBusyError(body)
        if resp.status_code >= 400:
            raise KaipokeApiError(resp.status_code, body)
        return body if isinstance(body, dict) else {"data": body}


# --- Module-level factory & override hook --------------------------------

_OVERRIDE: KaipokeClient | None = None


def set_test_client(client: KaipokeClient | None) -> None:
    """Test seam: inject a stub client without monkeypatching the constructor."""
    global _OVERRIDE
    _OVERRIDE = client


def get_kaipoke_client() -> KaipokeClient:
    """FastAPI dependency: per-request client (or a test override)."""
    if _OVERRIDE is not None:
        return _OVERRIDE
    return KaipokeClient()
