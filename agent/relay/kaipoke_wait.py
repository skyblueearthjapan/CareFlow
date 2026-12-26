"""カイポケの確認を、会話の中で人に渡して待つ係（設計 docs/plans/agent-kaipoke-human-assist-design-2026-12-26.md）。

流れ: 連携の停止を見つける（rk の知らせ・反映の直前）→ カード ``kaipoke.assist.request``（1 回の依頼に 1 枚）→
人が画面で確認を通す → つながったことを中継が ``GET /integrations/live`` で確かめる → ``kaipoke.assist.result`` →
CLI（Claude・Codex とも同じ ``_send_cli``）へ「続きを」と伝える。

- つながったかは backend の状態だけで決める。画面からの知らせは「見に行くきっかけ」。
- 確認画面の写し・操作・始める口には触れない（読むのは live だけ）。待ちの記録にも残さない。
- 待っていることは agent.settings に残す（中継を起こし直しても続く・migration なし）。
- 読む了承（rk.ops.kaipoke_read の案）は ``run_read`` だけが使う。書く道には入らず、了承された 1 回の読み取りだけを通す。
- 読み直しに新しい了承が要らないのは、有効な承認があるときと、止まった後の同じ依頼・同じ案の 1 回だけ（``_same_request``）。
- 承認の守りは変えない: 番号は 1 回きり・期限も同じ。止まったのが番号を使う前なら、読み直した中身が了承と
  同じときだけその番号で続ける。使った後（途中まで送れた等）は、残りをいつも新しい案と新しい了承で。
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable

from rk import RkError
from rk.kaipoke_state import WORKS, HumanCheckNeeded, kaipoke_ops, needed, read_state, recheck_plan
from rk.opsbase import Api, ApiError
from rk.ops.kaipoke import is_stopped_by_check, job_status
from rk.ops.kaipoke_read import read_op, run_read

from relay import approvals
from relay import events as ev
from relay.approvals import Refused

if TYPE_CHECKING:
    from relay.service import RelayService

PREFIX = "kaipoke_wait:"
#: これより長くつながらなければ、待つのをやめる（後から急に続きが始まらないように）
WAIT_MAX = timedelta(minutes=60)
#: 読み直し（カイポケから export）を待つ長さ（秒）。rk が中継を待つ 900 秒より短く
RECHECK_TIMEOUT = 600

HEAD = "【らく助の画面から】"
PAUSED_JA = "管理者が「やめる」と伝えていたら、始めずにそう答えてください。"


def plan_purpose(plan: dict) -> str | None:
    """カイポケへ行く案の種類: read（読むだけ）・send・import。ほかの案は None。"""
    names = {op.get("op") for op in plan.get("ops") or [] if isinstance(op, dict)}
    if "kaipoke-read" in names or plan.get("kind") == "kaipoke-read":
        return "read"
    return "send" if "kaipoke-send" in names else "import" if "kaipoke-import" in names else None


class KaipokeWaits:
    def __init__(self, svc: "RelayService"):
        self.svc = svc
        self._lock = threading.RLock()

    # ---------- 記録（会話ごとに 1 つ） ----------
    # card_id・state（open=待っている / connected / expired）・request_seq（カードを出した依頼）・opened_at・
    # approval＋sha（まだ使っていない書く承認）・plan_id（了承された案）・job_id（途中で止まった送信）・done（読み直した送信）・
    # read（止まった読む了承。もう 1 回だけ新しい了承なしで読める番号）・read_done（その 1 回を使った番号）
    def _get(self, session_id: str) -> dict:
        v = self.svc.store.get_setting(PREFIX + session_id)
        return dict(v) if isinstance(v, dict) else {}

    def _put(self, session_id: str, rec: dict) -> None:
        self.svc.store.set_setting(PREFIX + session_id, rec)

    def _open_records(self) -> dict[str, dict]:
        rows = self.svc.store.list_settings(PREFIX)
        return {k[len(PREFIX):]: v for k, v in rows.items() if isinstance(v, dict) and v.get("state") == "open"}

    def waiting_sessions(self) -> set[str]:
        try:
            return set(self._open_records())
        except Exception:  # noqa: BLE001  設定の表が読めなくても一覧は出す
            return set()

    def _state(self) -> dict:
        return read_state(self.svc.api_factory(None, None))

    def _robot_api(self) -> Api:
        api = self.svc.api_factory(None, None)
        if getattr(api, "http", None) is not None:
            api.http.timeout = RECHECK_TIMEOUT  # type: ignore[attr-defined]
        return api

    # ---------- 止まった ----------
    def open(self, session: dict, info: dict, *, plan_id: str | None = None, job_id: str | None = None,
             approval: str | None = None, sha: str | None = None, read: str | None = None) -> dict:
        """カードを出して待つ。同じ依頼では 2 枚目を出さない（つながった後にまた止まったら、同じカードを開き直す）。"""
        sid = session["id"]
        with self._lock:
            old = self._get(sid)
            seq = self.svc.store.last_event_seq(sid, "user.message")
            same_request = bool(old.get("card_id")) and old.get("request_seq") == seq
            showing = same_request and old.get("state") == "open"
            # 待っている間と、同じ依頼でまた止まったときは、分かったこと（使っていない承認・止まった送信）を引き継ぐ
            keep = old if old.get("state") == "open" or same_request else {}
            rec = {
                "card_id": keep.get("card_id") or "kw_" + secrets.token_hex(6),
                "state": "open", "request_seq": seq, "opened_at": self.svc.now().isoformat(),
                "done": old.get("done") or [], "read_done": old.get("read_done") or [],
                # 案が分かっていれば、その案のことだけを覚える（前の案の承認やジョブを混ぜない）
                **({"plan_id": plan_id, "approval": approval, "sha": sha, "job_id": job_id, "read": read} if plan_id
                   else {k: keep.get(k) for k in ("plan_id", "approval", "sha", "job_id", "read")}),
            }
            self._put(sid, rec)
        if not showing:
            self.svc.bus.emit(sid, {"type": "kaipoke.assist.request", "card_id": rec["card_id"],
                                    "can_assist": bool(info.get("can_assist")), "lost": bool(info.get("lost"))})
        return {**info, "card": True}

    def report(self, session: dict, work: str, job_id: str | None) -> dict:
        """rk からの知らせ。中継が自分で状態とジョブを確かめる（言われただけではカードを出さない）。"""
        if work not in WORKS:
            raise Refused("work は read・import・send のどれかです", 400)
        state = self._state()
        plan_id = self._plan_of_job(session, job_id) if job_id else None
        if state["blocked"]:
            self.open(session, needed(state, work), plan_id=plan_id, job_id=job_id if plan_id else None)
            return {"card": True}
        if plan_id:  # もうつながっている: カードは出さず、読み直しだけできるようにする
            sid = session["id"]
            with self._lock:
                rec = self._get(sid)
                if job_id not in (rec.get("done") or []):
                    self._put(sid, {**rec, "state": "connected", "approval": None, "sha": None, "read": None,
                                    "plan_id": plan_id, "job_id": job_id})
        return {"card": False}

    def _plan_of_job(self, session: dict, job_id: str) -> str | None:
        """確認画面で止まった送信が、この相談で反映した案のものなら、その案の id。"""
        try:
            job = job_status(self.svc.api_factory(None, None), job_id) or {}
        except (ApiError, RkError):
            return None
        sheet = str((job.get("params") or {}).get("sheet_id") or "")
        if not sheet or not is_stopped_by_check(job):
            return None
        for p in reversed(self.svc.store.list_plans(session["id"])):
            if p["status"] in ("applied", "failed") and any(
                    str(op.get("sheet_id")) == sheet for _, op in kaipoke_ops(p["plan_json"])):
                return str(p["id"])
        return None

    # ---------- つながった ----------
    def _take(self, session_id: str, card_id: str, state: str) -> bool:
        """open → state へ 1 回だけ替え、カードを済みにする（見回りと画面の知らせが重なっても 1 回）。"""
        with self._lock:
            rec = self._get(session_id)
            if rec.get("state") != "open" or rec.get("card_id") != card_id:
                return False
            self._put(session_id, {**rec, "state": state})
        self.svc.bus.emit(session_id, {"type": "kaipoke.assist.result", "card_id": card_id, "state": state})
        return True

    async def check(self, session_id: str | None = None) -> bool:
        """待っている会話があれば連携の状態を読み、つながっていたら続きを始めてもらう。"""
        rows = await asyncio.to_thread(self._open_records)
        if session_id is not None:
            rows = {k: v for k, v in rows.items() if k == session_id}
        if not rows:
            return False
        try:
            state = await asyncio.to_thread(self._state)
        except (ApiError, RkError):  # 読めないときは、まだ待つ
            return False
        connected = state["reachable"] and not state["blocked"] and not state["active"]
        for sid, rec in rows.items():
            if connected:
                if self._take(sid, rec["card_id"], "connected"):
                    await self._resume(sid, self._get(sid))
            elif self.svc.now() - datetime.fromisoformat(rec["opened_at"]) > WAIT_MAX:
                self._take(sid, rec["card_id"], "expired")
        return connected

    async def _resume(self, sid: str, rec: dict) -> None:
        session = self.svc.store.get_session(sid)
        if session is None or session.get("archived_at"):
            return
        try:
            await self.svc._send_cli(session, self._resume_text(sid, rec))
        except Refused:
            # ほかの相談が作業中など。つながったことは伝わっているので、人の一言で続けてもらう
            self.svc.bus.emit(sid, {**ev.error("kaipoke_resume", "カイポケにはつながりました。続けるときは「続けて」と送ってください",
                                               retry=False), "level": "warn"})

    def _resume_text(self, sid: str, rec: dict) -> str:
        head = f"{HEAD}カイポケにつながりました。前の依頼の続きを始めてください。{PAUSED_JA}\n"
        if rec.get("job_id"):
            return head + (
                "途中で止まった送信があります。前のシートは送り直さないでください。"
                f"python -m rk.ops.kaipoke recheck --job {rec['job_id']} を 1 回だけ実行し、送れた分・送れていない分・"
                "人が確かめる分を分けて伝えてください。残りを送るときは、読み直した差分シートで新しい案を作り、"
                "rk plan submit でもう一度了承を取ってください。")
        plan = self.svc.store.get_plan_by_id(rec["plan_id"]) if rec.get("plan_id") else None
        latest = self.svc.store.latest_plan(sid)
        if plan is not None and latest is not None and latest["id"] != plan["id"]:
            plan = None  # 待っている間に新しい案が出た。前の案の続きは勧めない
        if rec.get("read") and plan is not None:
            return head + (
                f"カイポケを読む了承（案 {plan['version']}）は、このまま 1 回だけ使えます。同じ plan.json のまま "
                f"rk apply <案 {plan['version']} の plan.json> --approved {rec['read']} を実行してください。"
                "ほかの週・ほかの種類・もう一度読むときは、読む案を出して新しい了承を取ってください。")
        if rec.get("approval") and plan is not None:
            return head + (
                f"案 {plan['version']} の承認番号 {rec['approval']} はまだ使っていません。同じ plan.json のまま "
                f"rk apply <案 {plan['version']} の plan.json> --approved {rec['approval']} を実行してください。"
                "中継がカイポケを読み直し（1〜2 分）、了承された中身と同じならそのまま続けます。"
                "違うとき・期限が切れたときは断るので、返ってきた内容で新しい案を作り、rk plan submit でもう一度了承を取ってください。")
        if plan is not None:
            return head + (
                f"案 {plan['version']} は、書き始める前に止まりました（何も書いていません）。"
                "python -m rk.ops.kaipoke recheck を 1 回だけ実行して読み直し、返ってきた内容で新しい案を作って、"
                "rk plan submit でもう一度了承を取ってください。")
        return head + ("カイポケを読む案を出すところだったなら、その案をもう一度 rk plan submit してください。"
                       "送信・取り込みの案を出すところだったなら、先に読む案でカイポケを読み直してください。"
                       "読み取りや差分は、はじめから取り直してください。")

    # ---------- 了承を求める前 ----------
    def before_submit(self, session: dict, plan: dict) -> None:
        """案を画面に出す前。止まっていれば了承を求めずにカードを出す（了承だけ取って動かない、をなくす）。"""
        read_op(plan)  # 読む案の形（ほかの操作と混ぜていないか）
        ops = kaipoke_ops(plan)
        if not ops:
            return
        state = self._state()
        if state["blocked"]:
            raise HumanCheckNeeded(self.open(session, needed(state, plan_purpose(plan) or "read")))

    def _same_request(self, sid: str, plan_id: str) -> bool:
        """その案が今も最新で、了承を求めた後に新しい依頼（人の文）が来ていないか。"""
        latest = self.svc.store.latest_plan(sid)
        last = self.svc.store.last_event_seq
        return bool(latest) and latest["id"] == plan_id and last(sid, "user.message") < last(sid, "approval.request")

    # ---------- 読むだけの案 ----------
    def _read_again(self, session: dict, code: str, sha: str) -> dict | None:
        """止まった読む了承で、もう 1 回だけ読めるか（同じ人・同じ相談・同じ案・同じ依頼）。読めるならその案。"""
        ap = self.svc.store.get_approval(code)
        if (ap is None or self._get(session["id"]).get("read") != code or ap["session_id"] != session["id"]
                or str(ap["user_id"]) != str(session["user_id"]) or ap["kind"] != "apply"
                or ap["decision"] != "approve" or ap["plan_sha256"] != sha
                or not self._same_request(session["id"], ap["plan_id"])):
            return None
        plan = self.svc.store.get_plan_by_id(ap["plan_id"])
        return plan if plan and plan["plan_sha256"] == sha and plan["status"] in ("approved", "failed") else None

    def run_read(self, session: dict, plan: dict, code: str, sha: str) -> dict:
        """了承された読み取りを 1 回だけ動かす。書く道（apply_plan・バックアップ・反映の記録）は通らない。"""
        op = read_op(plan)
        assert op is not None
        sid = session["id"]
        again = False
        try:
            _, prow = approvals.check(self.svc.store, code=code, session=session, kind="apply", sha=sha,
                                      now=self.svc.now())
        except Refused:
            prow = self._read_again(session, code, sha)
            if prow is None:
                raise
            again = True
        assert prow is not None
        state = self._state()
        if state["blocked"]:  # まだ読んでいない。番号も、もう 1 回の分も使わない
            raise HumanCheckNeeded(self.open(session, needed(state, "read"), plan_id=prow["id"], read=code))
        with self._lock:
            rec = self._get(sid)
            if again:
                if rec.get("read") != code:
                    raise Refused("止まった後にもう一度読めるのは 1 回だけです。読む案を出して、新しい了承を取ってください", 409)
            elif not self.svc.store.consume_approval(code, self.svc.now()):
                raise Refused("その承認番号はもう使われています（読めるのは 1 回だけです）", 409)
            # 覚えていた続きは、ここで使い切る。もう 1 回の分は、読んでいる途中で止まったときだけ残す
            done = [*(rec.get("read_done") or []), *([code] if again else [])][-20:]
            self._put(sid, {**rec, "plan_id": None, "approval": None, "sha": None, "job_id": None, "read": None,
                            "read_done": done})
        if rec.get("state") == "open":
            self._take(sid, rec["card_id"], "connected")
        self.svc.store.set_plan_status(prow["id"], "applying")

        def stopped(info: dict) -> HumanCheckNeeded:
            left = code not in (self._get(sid).get("read_done") or [])
            return HumanCheckNeeded(self.open(session, info, **({"plan_id": prow["id"], "read": code} if left else {})))

        try:
            res = self._robot_read(session, "kaipoke-read", f"{op['read']} {op['week_start']}", "read",
                                   lambda api: run_read(api, op), stopped)
        except Exception:
            self.svc.store.set_plan_status(prow["id"], "failed")
            raise
        self.svc.store.set_plan_status(prow["id"], "applied")
        return {**res, "next": "要点を見せてから、送信・取り込みは別の案で了承を取る（この了承では書けません）"}

    # ---------- 続ける前の読み直し ----------
    def before_apply(self, session: dict, plan: dict, code: str, sha: str) -> None:
        """反映の直前（承認番号を使う前）。止まっていれば番号を使わずに待ち、続きなら読み直して比べる。"""
        ops = kaipoke_ops(plan)
        if not ops:
            return
        sid = session["id"]
        rec = self._get(sid)
        paused = bool(code) and rec.get("approval") == code and rec.get("sha") == sha
        expired: Refused | None = None
        try:
            _, prow = approvals.check(self.svc.store, code=code, session=session, kind="apply", sha=sha,
                                      now=self.svc.now())
        except Refused as e:
            latest = self.svc.store.latest_plan(sid)
            if (e.status != 410 or not paused or latest is None or latest["id"] != rec.get("plan_id")
                    or not self._same_request(sid, latest["id"])):
                raise
            prow, expired = latest, e  # 確認を待つ間に期限が切れた。読み直してから、もう一度了承を取ってもらう
        assert prow is not None
        work = "send" if any(o.name == "kaipoke-send" for o, _ in ops) else "import"

        def stopped(info: dict) -> HumanCheckNeeded:
            return HumanCheckNeeded(self.open(session, info, plan_id=prow["id"], approval=code, sha=sha))

        state = self._state()
        if state["blocked"]:
            raise stopped(needed(state, work))
        if not paused:
            return
        if rec.get("state") == "open":
            self._take(sid, rec["card_id"], "connected")
        res = self._recheck(session, plan, None, stopped)
        with self._lock:  # 読み直しは 1 回の停止に 1 回だけ
            self._put(sid, {**self._get(sid), "approval": None, "sha": None, "plan_id": None})
        if res["same"] and expired is None:
            return
        why = ("待っている間に、了承の期限が切れました。" if res["same"]
               else "カイポケを読み直したところ、了承された中身と違いました。")
        self.svc.store.set_plan_status(prow["id"], "stale")
        self.svc.bus.emit(sid, self.svc._plan_event(session, self.svc.store.get_plan_by_id(prow["id"])))
        raise Refused(f"{why}まだ何も書いていません。下の読み直した内容で新しい案を作り、rk plan submit で"
                      f"もう一度了承を取ってください\n{json.dumps(res, ensure_ascii=False, default=str)}", 409)

    def recheck(self, session: dict, job_id: str | None) -> dict:
        """承認番号を使った後に止まったものの読み直し。この相談で了承された案の範囲を、1 回の停止につき 1 回だけ。"""
        sid = session["id"]
        rec = self._get(sid)
        plan = self.svc.store.get_plan_by_id(rec["plan_id"]) if rec.get("plan_id") else None
        if plan is None or rec.get("approval") or rec.get("read") or rec.get("job_id") != job_id:
            raise Refused("読み直しができるのは、この相談で送っている途中に止まったときだけです（1 回だけ）", 403)
        if not self._same_request(sid, plan["id"]):
            how = f" --job {job_id}" if job_id else ""
            raise Refused("新しい依頼の後なので、カイポケを読むには新しい了承が要ります。"
                          f"python -m rk.ops.kaipoke_read diff --week-start <月曜>{how} --out <案> で読む案を作り、"
                          "rk plan submit で出してください", 403)

        def stopped(info: dict) -> HumanCheckNeeded:
            return HumanCheckNeeded(self.open(session, info, plan_id=plan["id"], job_id=job_id))

        state = self._state()
        if state["blocked"]:
            raise stopped(needed(state, "send"))
        if rec.get("state") == "open":
            self._take(sid, rec["card_id"], "connected")
        res = self._recheck(session, plan["plan_json"], job_id, stopped)
        with self._lock:
            now = self._get(sid)
            self._put(sid, {**now, "plan_id": None, "job_id": None,
                            "done": [*(now.get("done") or []), *([job_id] if job_id else [])][-20:]})
        return res

    def _recheck(self, session: dict, plan: dict, job_id: str | None, stopped: Any) -> dict:
        return self._robot_read(session, "kaipoke-recheck", f"job={job_id or '-'}", "send",
                                lambda api: recheck_plan(api, plan, job_id), stopped)

    def _robot_read(self, session: dict, kind: str, target: str, work: str, fn: Callable[[Api], dict],
                    stopped: Callable[[dict], HumanCheckNeeded]) -> dict:
        self.svc.progress(session, "カイポケを読んでいます（1〜2 分）")
        t0 = self.svc.now()
        status = 0
        api = self._robot_api()
        try:
            res = fn(api)
            status = 200
            return res
        except Exception as e:  # noqa: BLE001  読み直せないときは、書かずに止める
            status = e.status if isinstance(e, ApiError) else 0
            state = self._state()
            if state["blocked"]:
                raise stopped(needed(state, work)) from None
            why = (e.body.get("detail") if isinstance(e, ApiError) and isinstance(e.body, dict)
                   else str(e) if isinstance(e, RkError) else None)
            raise Refused(f"カイポケを読めなかったので、まだ何も書いていません（{why or type(e).__name__}）。"
                          "試し直さず、管理者に伝えてください", 409) from None
        finally:
            ms = int((self.svc.now() - t0).total_seconds() * 1000)
            self.svc.record_tool_call(session, kind, target, status, ms)
