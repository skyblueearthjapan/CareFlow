"""カイポケ連携が確認画面で止まっているか（設計 docs/plans/agent-kaipoke-human-assist-design-2026-12-26.md）。

- 止まっていたら ``HumanCheckNeeded``（決まった形 ``human_check_needed``）で返して終わる。待って試し直すことはしない。
- 読むのは ``GET /integrations/live`` だけ。確認画面の写し・操作・始める口には触らない（rk.transport が断る）。
- 停止の欄の無い古い backend・RPA は「止まっていない」とみなす（今までどおり動く）。
"""

from __future__ import annotations

import contextlib
import json
import sys
from typing import Any, Iterator

from rk import RkError
from rk.opsbase import Api, ApiError, load_all

CODE = "human_check_needed"
#: 連携が止まっていて人を待つときの終了コード（1 = エラー・2 = 途中で止まった、と分ける）
EXIT_CODE = 3
WORKS = ("read", "import", "send")
#: backend の停止の文（services/kaipoke の HUMAN_CHECK_MESSAGE・NOT_CONNECTED_MESSAGE）の頭
_STOP_MARKS = ("カイポケの確認画面", "カイポケとつながっていない")


class HumanCheckNeeded(ApiError):
    """連携が止まっている。info = 決まった形（code・work・lost・can_assist・message・途中まで送れた行）。"""

    def __init__(self, info: dict):
        super().__init__(503, info)
        self.info = info

    def __str__(self) -> str:
        return str(self.info.get("message") or CODE)


def read_state(api: Api) -> dict:
    """連携の今: {reachable, blocked, lost, since, can_assist, active}。読めなければ「止まっていない」。"""
    try:
        live = api.get("/integrations/live", {"tail": 1})
    except ApiError:
        live = None
    live = live if isinstance(live, dict) else {}
    check, assist = live.get("humanCheck") or {}, live.get("humanAssist") or {}
    return {"reachable": live.get("reachable") is True, "blocked": check.get("blocked") is True,
            "lost": check.get("lost") is True, "since": check.get("since"),
            "can_assist": assist.get("enabled") is True, "active": assist.get("active") is True}


def is_connected(state: dict) -> bool:
    """カイポケを動かしてよいか。連携に届く・止まっていない・人が確認を通している最中でない、の 3 つがそろったとき。"""
    return bool(state["reachable"]) and not state["blocked"] and not state["active"]


def needed(state: dict, work: str, **extra: Any) -> dict:
    """決まった形。extra = 途中まで送れた結果（job_id・sent・not_sent・unknown・failed）。"""
    head = ("管理者が、いまカイポケの確認を進めています。" if state.get("active") and not state.get("blocked")
            else "カイポケとつながっていないため、連携が止まっています。" if state.get("lost")
            else "カイポケの確認画面が出たため、連携が止まっています。")
    tail = ("管理者が確認を通してつなぐまで、ここで待ってください（試し直さない）。" if state.get("can_assist")
            else "つながるまで待ってください（試し直さない）。急ぐ予定は、保存した CSV から取り込めます。")
    return {"code": CODE, "work": work, "lost": bool(state.get("lost")), "since": state.get("since"),
            "can_assist": bool(state.get("can_assist")), "message": head + tail, **extra}


def ensure_connected(api: Api, work: str) -> None:
    """動かす前に見る。止まっていればロボットを動かさない。"""
    state = read_state(api)
    if state["blocked"] or state["active"]:
        raise HumanCheckNeeded(needed(state, work))


def _stop_text(e: Exception) -> bool:
    if isinstance(e, ApiError) and e.status not in (502, 503):  # 409（ほかの作業中）などは、そのまま返す
        return False
    text = json.dumps(e.body, ensure_ascii=False, default=str) if isinstance(e, ApiError) else str(e)
    return any(m in text for m in _STOP_MARKS)


@contextlib.contextmanager
def guarded(api: Api, work: str) -> Iterator[None]:
    """カイポケへ行く呼び出しを囲む: 動かす前に見て、確認画面で断られたら決まった形に替える。"""
    ensure_connected(api, work)
    try:
        yield
    except HumanCheckNeeded:
        raise
    except (ApiError, RkError) as e:
        if not _stop_text(e) and not (isinstance(e, ApiError) and e.status == 503):
            raise
        state = read_state(api)
        if not _stop_text(e) and not state["blocked"]:
            raise
        raise HumanCheckNeeded(needed(state, work)) from None


def kaipoke_ops(plan: dict) -> list[tuple[Any, dict]]:
    """案の操作のうち、カイポケのロボットを動かすもの（部品, 操作）。"""
    reg = load_all()
    out = []
    for op in plan.get("ops") or []:
        impl = reg.get(str(op.get("op") or "")) if isinstance(op, dict) else None
        if impl is not None and impl.needs_kaipoke(op):
            out.append((impl, op))
    return out


class _SharedRead:
    """同じ週の読み取りは 1 回だけ（月をまたぐ週を月ごとに分けた送信でも、カイポケから読むのは週ごとに 1 回）。"""

    def __init__(self, api: Api):
        self._api, self._done = api, {}

    def get(self, path: str, params: dict | None = None) -> Any:
        return self._api.get(path, params)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        key = (method, path, (body or {}).get("weekStart"), (body or {}).get("weekEnd"))
        if key not in self._done:
            self._done[key] = self._api.call(method, path, body)
        return self._done[key]


def recheck_plan(api: Api, plan: dict, job_id: str | None = None) -> dict:
    """つながり直した後: カイポケを読み直し、了承された中身と同じかを比べる（カイポケへは書かない・1〜2 分）。

    job_id = 途中で止まった送信。行ごとに、読み直して分かった「送れた／送れていない／人が確かめる」を付ける。
    """
    shared = _SharedRead(api)
    ops = [impl.recheck(shared, op, job_id) for impl, op in kaipoke_ops(plan)]
    return {"same": bool(ops) and all(o["same"] for o in ops), "ops": ops}


def report(cfg: Any, e: HumanCheckNeeded) -> int:
    """決まった形を出して終わる。中継の中なら、会話のカードを出してもらう（中継が自分で状態を確かめる）。"""
    info = dict(e.info)
    if getattr(cfg, "mode", None) == "relay" and not info.get("card"):
        from rk.transport import relay_client
        try:
            info.update(relay_client(cfg).request("POST", "/rk/kaipoke-wait",
                                                  {"work": info.get("work"), "job_id": info.get("job_id")}))
        except RkError as err:  # カードを出せなくても、止まっていることは返す
            print(f"注意: 会話にカードを出せませんでした（{err}）", file=sys.stderr)
    print(json.dumps(info, ensure_ascii=False, indent=2, default=str))
    return EXIT_CODE
