"""カイポケの確認を、会話の中で人に渡して待つ係（設計 docs/plans/agent-kaipoke-human-assist-design-2026-12-26.md）。

流れ: 連携の停止を見つける（rk の知らせ・反映の直前）→ カード ``kaipoke.assist.request``（1 回の依頼に 1 枚）→
人が画面で確認を通す → つながったことを中継が ``GET /integrations/live`` で確かめる → ``kaipoke.assist.result`` →
CLI（Claude・Codex とも同じ ``_send_cli``）へ「続きを」と伝える。

- つながったかは backend の状態だけで決める。画面からの知らせは「見に行くきっかけ」。
- 確認画面の写し・操作・始める口には触れない（読むのは live だけ）。待ちの記録にも残さない。
- 待っていることは agent.settings に残す（中継を起こし直しても続く・migration なし）。
- 読む了承（rk.ops.kaipoke_read の案）は ``run_read`` だけが使う。書く道には入らず、了承された 1 回の読み取りだけを通す。
- 読み直しに新しい了承が要らないのは、有効な承認があるときと、止まった後の同じ依頼・同じ案の 1 回だけ（``_same_request``）。
- 人が何か書いたら・［続けない］や［止める］を押したら・質問にはっきり続ける答え（``GO_ANSWERS``）以外で答えたら、
  その会話のカイポケ行きの番号を全部その場で使えなくする（``supersede``・``cancel``。カードが無くても、待ちの記録が
  知らない番号も）。その後の新しい了承は使える。書く直前にも見る（``before_write``）。
- 動かしてよいかの判断は ``_gate`` の 1 か所（連携に届く・止まっていない・人が確認している最中でない）。
- 読み直しは、動かす前に使い切る（``spent``・``done``）。確認画面で止まったときだけ戻す（``open``）。
- 中継が自分で流した送信だけは、AI が話し終えた後も見回りで見て、止まっていればカードを出す（``_watch_jobs``）。
- 承認の守りは変えない: 番号は 1 回きり・期限も同じ。止まったのが番号を使う前なら、読み直した中身が了承と
  同じときだけその番号で続ける。使った後（途中まで送れた等）は、残りをいつも新しい案と新しい了承で。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable

from rk import RkError
from rk.kaipoke_state import WORKS, HumanCheckNeeded, is_connected, kaipoke_ops, needed, read_state, recheck_plan
from rk.opsbase import Api, ApiError
from rk.ops.kaipoke import is_stopped_by_check, job_status
from rk.ops.kaipoke_read import read_op, run_read

from relay import approvals
from relay import events as ev
from relay.approvals import Refused

if TYPE_CHECKING:
    from relay.service import RelayService

log = logging.getLogger(__name__)

PREFIX = "kaipoke_wait:"
#: 中継が流した送信（会話ごと。[{job_id, plan_id, at}]）。終わるか、時間が過ぎたら外す
JOBS_PREFIX = "kaipoke_jobs:"
WATCH_MAX = timedelta(hours=3)
#: これより長くつながらなければ、待つのをやめる（後から急に続きが始まらないように）
WAIT_MAX = timedelta(minutes=60)
#: 読み直し（カイポケから export）を待つ長さ（秒）。rk が中継を待つ 900 秒より短く
RECHECK_TIMEOUT = 600

HEAD = "【らく助の画面から】"
#: 止まったときに引き継ぐこと。待つのをやめる・新しい依頼が来た・使い切ったときは、まとめて忘れる
CARRY = ("plan_id", "approval", "sha", "job_id", "read", "progress")
FORGET = dict.fromkeys(CARRY)
#: 質問カードの答えのうち、前の了承をそのまま使ってよいもの。丸ごと一致したときだけ（ほかの答えは全部、番号を使えなくする。
#: 断る言い方は数えきれないため）。元: AGENTS.md の標準の選択肢・画面の了承のボタン・続きを始めるかの答え
GO_ANSWERS = frozenset({"この案で反映する", "カイポケを読む", "続ける", "送る", "取り込む"})
WAIT_ANSWER = "待つ"  # カードがまだ開いている間だけ、続ける答えとみなす
_MARK = re.compile(r"\s*[(（]\s*(?:おすすめ|recommended)\s*[)）]\s*$", re.IGNORECASE)
NEW_PLAN_JA = "前の了承は使えません。続けるときは、カイポケを読む案から出し直して、もう一度了承を取ってください"
VOIDED_JA = "前の了承は使えなくなりました。続けるときは、もう一度了承してください"  # 人へ


def plan_purpose(plan: dict) -> str | None:
    """カイポケへ行く案の種類: read（読むだけ）・send・import。ほかの案は None。"""
    names = {op.get("op") for op in plan.get("ops") or [] if isinstance(op, dict)}
    if "kaipoke-read" in names or plan.get("kind") == "kaipoke-read":
        return "read"
    return "send" if "kaipoke-send" in names else "import" if "kaipoke-import" in names else None


class _Watching:
    """反映に渡す rk の口。カイポケへの送信を頼んだときの応答から、ジョブの番号だけを覚える。"""

    def __init__(self, api: Api, seen: Callable[[str], None]):
        self._api, self._seen = api, seen

    def __getattr__(self, name: str) -> Any:
        return getattr(self._api, name)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        res = self._api.call(method, path, body)
        job = (res.get("jobId") or res.get("job_id")) if isinstance(res, dict) else None
        if path == "/integrations/apply" and job:
            self._seen(str(job))
        return res


class KaipokeWaits:
    def __init__(self, svc: "RelayService"):
        self.svc = svc
        self._lock = threading.RLock()
        self._writing: dict[str, str] = {}  # いま書いている会話 → 案の種類（［止める］では止まらない）
        self._reading: set[str] = set()  # いまカイポケを読んでいる会話
        self._halted: set[str] = set()  # ［止める］を押したが、DB の番号を使えなくできなかった会話（新しい了承で外す）

    # ---------- 記録（会話ごとに 1 つ） ----------
    # card_id・state（open=待っている / connected / expired / cancelled）・request_seq（カードを出した依頼）・opened_at・
    # approval＋sha（まだ使っていない書く承認）・plan_id（了承された案）・job_id（途中で止まった送信）・done（読み直した送信）・
    # read（止まった読む了承。もう 1 回だけ新しい了承なしで読める番号）・read_done（その 1 回を使った番号）・
    # spent（読み直しを使い切った書く承認）・progress（[済んだ件数, 全部の件数]）・
    # superseded（新しい依頼が来て、前の番号を使えなくした）・resume（質問の答えを待ってから続きを伝える）・
    # stopped（人が止めた時点の、最後の了承の番号順。それまでの了承では、もう始めない）
    def _get(self, session_id: str) -> dict:
        v = self.svc.store.get_setting(PREFIX + session_id)
        return dict(v) if isinstance(v, dict) else {}

    def _put(self, session_id: str, rec: dict) -> None:
        self.svc.store.set_setting(PREFIX + session_id, rec)

    def _records(self) -> dict[str, dict]:
        """見回りで見る会話: 確認を待っているものと、つながったが質問の答えを待っているもの。"""
        rows = self.svc.store.list_settings(PREFIX)
        return {k[len(PREFIX):]: v for k, v in rows.items()
                if isinstance(v, dict) and (v.get("state") == "open" or v.get("resume"))}

    def waiting_sessions(self) -> set[str]:
        try:
            return {k for k, v in self._records().items() if v.get("state") == "open"}
        except Exception:  # noqa: BLE001  設定の表が読めなくても一覧は出す
            return set()

    def _state(self) -> dict:
        return read_state(self.svc.api_factory(None, None))

    def _gate(self, work: str, stopped: Callable[[dict], HumanCheckNeeded]) -> None:
        """カイポケを動かす前の関所。通るのは is_connected のときだけ（番号も読み直しの 1 回分も、まだ使わない）。"""
        state = self._state()
        if is_connected(state):
            return
        if state["blocked"] or state["active"]:
            raise stopped(needed(state, work))
        raise Refused("カイポケ連携の状態を読めないので、始めていません（了承の番号は使っていません）。"
                      "試し直さず、管理者に伝えてください", 503)

    def _robot_api(self) -> Api:
        api = self.svc.api_factory(None, None)
        if getattr(api, "http", None) is not None:
            api.http.timeout = RECHECK_TIMEOUT  # type: ignore[attr-defined]
        return api

    # ---------- 止まった ----------
    def open(self, session: dict, info: dict, *, plan_id: str | None = None, job_id: str | None = None,
             approval: str | None = None, sha: str | None = None, read: str | None = None,
             progress: list[int] | None = None) -> dict:
        """カードを出して待つ。同じ依頼では 2 枚目を出さない（つながった後にまた止まったら、同じカードを開き直す）。

        渡された番号と送信は、まだ続けられるものとして戻す（使い切った印を外す）。了承を求めた後に新しい依頼が
        来ていたら、番号は戻さずに使えなくする。別の案の番号を覚えていたら、上書きする前に使えなくする。
        途中で止まった送信がまだ残っているときは、そちらを確かめるのが先（後の案の番号は使えなくする）。
        """
        sid = session["id"]
        job_given = job_id
        superseded = bool(plan_id and (approval or read)) and not self._same_request(sid, plan_id)
        voided = False
        if superseded and plan_id:
            voided = self._void(session, plan_id)
            plan_id = approval = sha = read = None
        with self._lock:
            old = self._get(sid)
            lost = old.get("plan_id") if old.get("approval") or old.get("read") else None
            if plan_id and lost and str(lost) != str(plan_id):
                self._void(session, lost)
            seq = self.svc.store.last_event_seq(sid, "user.message")
            same_request = bool(old.get("card_id")) and old.get("request_seq") == seq
            showing = same_request and old.get("state") == "open"
            # 待っている間と、同じ依頼でまた止まったときは、分かったこと（使っていない承認・止まった送信）を引き継ぐ
            keep = old if old.get("state") == "open" or same_request else {}
            if approval and plan_id and keep.get("job_id") and str(keep.get("plan_id")) != str(plan_id):
                voided = self._void(session, plan_id)
                plan_id = approval = sha = None
            if read:  # 読む案が止まっても、途中で止まった送信のことは忘れない
                job_id = job_id or keep.get("job_id")
            rec = {
                "card_id": keep.get("card_id") or "kw_" + secrets.token_hex(6),
                "state": "open", "request_seq": seq, "opened_at": self.svc.now().isoformat(),
                "done": [j for j in old.get("done") or [] if read or j != job_given], "read_done": old.get("read_done") or [],
                "spent": [c for c in old.get("spent") or [] if c != approval], "superseded": superseded,
                "stopped": old.get("stopped"),
                # 案が分かっていれば、その案のことだけを覚える（前の案の承認やジョブを混ぜない）
                **({"plan_id": plan_id, "approval": approval, "sha": sha, "job_id": job_id, "read": read,
                    "progress": progress} if plan_id
                   else {**FORGET, "job_id": job_id or keep.get("job_id")} if superseded
                   else {k: keep.get(k) for k in CARRY}),
            }
            self._put(sid, rec)
        if not showing:
            self.svc.bus.emit(sid, {"type": "kaipoke.assist.request", "card_id": rec["card_id"],
                                    "can_assist": bool(info.get("can_assist")), "lost": bool(info.get("lost"))})
        if voided:
            self._notice(sid, VOIDED_JA)
        return {**info, "card": True}

    def report(self, session: dict, work: str, job_id: str | None) -> dict:
        """rk からの知らせ。中継が自分で状態とジョブを確かめる（言われただけではカードを出さない）。"""
        if work not in WORKS:
            raise Refused("work は read・import・send のどれかです", 400)
        state = self._state()
        plan_id = self._plan_of_job(session, job_id) if job_id else None
        if job_id in (self._get(session["id"]).get("done") or []):
            plan_id = None  # もう読み直した送信。同じ停止では、もう一度は読み直さない
        if state["blocked"] or state["active"]:
            self.open(session, needed(state, work), plan_id=plan_id, job_id=job_id if plan_id else None)
            return {"card": True}
        if plan_id:  # もうつながっている: カードは出さず、読み直しだけできるようにする
            sid = session["id"]
            with self._lock:
                rec = self._get(sid)
                self._put(sid, {**rec, **FORGET, "state": "connected", "plan_id": plan_id, "job_id": job_id})
            if (rec.get("approval") or rec.get("read")) and str(rec.get("plan_id")) != plan_id:
                self._void(session, rec["plan_id"])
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

    # ---------- 前の了承をやめる ----------
    def _void(self, session: dict, plan_id: str) -> bool:
        """案の、まだ使っていない番号を使えなくする。戻り値: まだ使えた番号を、いま使えなくしたか。"""
        sid = session["id"]
        gone = self.svc.store.replace_open_approvals(sid, "apply", plan_id, None)
        plan = self.svc.store.get_plan_by_id(plan_id)
        if plan is None or plan["status"] != "approved":  # 前の案・やめた案の番号は、もともと使えない
            return False
        self.svc.store.set_plan_status(plan_id, "stale")
        self.svc.bus.emit(sid, self.svc._plan_event(session, self.svc.store.get_plan_by_id(plan_id)))
        return any(self.svc.now() < at for at in gone)

    def _void_all(self, session: dict) -> bool:
        """この会話の、カイポケへ行く案（読む・取り込む・送る）の番号を全部使えなくする。待ちの記録は見ない。"""
        return any([self._void(session, p["id"]) for p in self.svc.store.list_plans(session["id"])
                    if plan_purpose(p["plan_json"])])

    def _read_left(self, rec: dict) -> bool:
        """止まった読む了承で、もう 1 回だけ読めるままか（新しい案が出ていたら、もう読めない）。"""
        plan = self.svc.store.get_plan_by_id(rec["plan_id"]) if rec.get("read") and rec.get("plan_id") else None
        latest = self.svc.store.latest_plan(plan["session_id"]) if plan else None
        return plan is not None and latest["id"] == plan["id"] and plan["status"] in ("approved", "failed")

    def supersede(self, session: dict) -> None:
        """人が新しく何か伝えた・止めた。カイポケ行きの案がある会話なら、前の番号を全部使えなくする（カードが無くても）。

        まだ使えた番号（もう 1 回だけ読める番号も）を使えなくしたときは、会話に 1 行出す。
        """
        sid = session["id"]
        with self._lock:
            rec = self._get(sid)
            if not rec and not any(plan_purpose(p["plan_json"]) for p in self.svc.store.list_plans(sid)):
                return
            job = {k: rec.get(k) for k in ("plan_id", "job_id")} if rec.get("job_id") else {}
            self._put(sid, {**rec, **FORGET, **job, "superseded": True, "stopped": self._last_approval(sid)})
            left = self._read_left(rec)
            voided = self._void_all(session) or left
        if voided:
            self._notice(sid, VOIDED_JA)

    def answered(self, session: dict, answers: Any) -> None:
        """質問カードへの答え。はっきり続ける答え 1 つだけなら番号を残し、ほかは全部、前の番号を使えなくする。"""
        got = list(answers.values()) if isinstance(answers, dict) else [answers]
        if len(got) == 1 and isinstance(got[0], list):
            got = got[0]
        said = _MARK.sub("", str(got[0])).strip() if len(got) == 1 else ""
        if said in GO_ANSWERS or (said == WAIT_ANSWER and self._get(session["id"]).get("state") == "open"):
            return
        self.supersede(session)

    def stop_pressed(self, session: dict) -> None:
        """［止める］。前の番号を使えなくする。もう始まった送信・取り込み・読み取りは止まらないので、そう伝える。"""
        sid = session["id"]
        with self._lock:  # before_write と順番をつける（止めたか、もう始まったかのどちらか）
            self._halted.add(sid)
            try:
                self.supersede(session)
                self._halted.discard(sid)
            except Exception as e:  # noqa: BLE001  DB に書けなくても、メモリの印で始めさせない
                log.error("止めたが、前の了承を使えなくできませんでした（会話 %s・%s）", sid, type(e).__name__)
            writing, reading = self._writing.get(sid), sid in self._reading
        if writing == "import":
            self._notice(sid, "カイポケからの取り込みは、もう始まっているので止められません。終わったら結果を出します")
        elif writing or self.svc.store.get_setting(JOBS_PREFIX + sid):
            self._notice(sid, "カイポケへ送り始めた分は、止められません。どこまで送れたかは、カイポケ連携の画面で確かめてください")
        elif reading:
            self._notice(sid, "カイポケの読み取りは、もう始まっています。らく助の予定も、カイポケの予定も変わりません")

    def approved(self, session: dict) -> None:
        """新しい了承が出た。止めた印を外す（前の番号は、新しい了承を出すときに使えなくなっている）。"""
        self._halted.discard(session["id"])

    async def cancel(self, session: dict, user: Any, card_id: str) -> None:
        """［続けない］。待つのをやめ、番号も使えなくする。つながっても続きは始めない。"""
        if not self._take(session["id"], card_id, "cancelled"):
            rec = self._get(session["id"])
            if rec.get("state") != "connected" or rec.get("card_id") != card_id:
                raise Refused("この確認は、もう待っていません", 409)
            self.supersede(session)  # 押すのと同時につながった。続きは始めさせない
        try:
            await self.svc._send_cli(session, f"{HEAD}{user.username or '管理者'}さんが、カイポケの続きをやめると決めました。"
                                              "送信も取り込みも読み取りも始めないでください。前の了承は使えません。")
        except Exception:  # noqa: BLE001  伝えられなくても、番号はもう使えない
            pass

    # ---------- つながった ----------
    def _take(self, session_id: str, card_id: str, state: str) -> bool:
        """open → state へ 1 回だけ替え、カードを済みにする（見回りと画面の知らせが重なっても 1 回）。

        つながらないまま終わるとき（expired・cancelled）は、覚えていた番号・案・送信も忘れる。
        """
        with self._lock:
            rec = self._get(session_id)
            if rec.get("state") != "open" or rec.get("card_id") != card_id:
                return False
            gone = {} if state == "connected" else {
                **FORGET, "done": [*(rec.get("done") or []), *([rec["job_id"]] if rec.get("job_id") else [])][-20:]}
            if state == "cancelled":
                gone["stopped"] = self._last_approval(session_id)
            self._put(session_id, {**rec, **gone, "state": state})
        left = self._read_left(rec)
        voided = state != "connected" and (self._void_all({"id": session_id}) or left)
        self.svc.bus.emit(session_id, {"type": "kaipoke.assist.result", "card_id": card_id, "state": state})
        if voided and state != "cancelled":  # ［続けない］は、カードの文で分かる
            self._notice(session_id, VOIDED_JA)
        return True

    async def check(self, session_id: str | None = None) -> bool:
        """待っている会話があれば連携の状態を読み、つながっていたら続きを始めてもらう。"""
        if session_id is None:
            await asyncio.to_thread(self._watch_jobs)
        rows = await asyncio.to_thread(self._records)
        if session_id is not None:
            rows = {k: v for k, v in rows.items() if k == session_id}
        for sid, rec in list(rows.items()):  # 時間切れを先に見る（中継が長く止まった後に、急に続きを始めない）
            if self.svc.now() - datetime.fromisoformat(rec["opened_at"]) <= WAIT_MAX:
                continue
            del rows[sid]
            if rec.get("state") == "open":
                self._take(sid, rec["card_id"], "expired")
            else:  # つながったまま、質問への答えを待っていた
                with self._lock:
                    self._put(sid, {**self._get(sid), **FORGET, "state": "expired", "resume": False})
                self._void_all({"id": sid})
                self._notice(sid, "時間がたったので、カイポケの続きは始めていません。続けるときは、もう一度お願いしてください")
        if not rows:
            return False
        try:
            state = await asyncio.to_thread(self._state)
        except (ApiError, RkError):  # 読めないときは、まだ待つ
            return False
        connected = is_connected(state)
        for sid, rec in rows.items():
            if not connected:
                continue
            if rec.get("resume"):  # つながったが、先に質問への答えを待っていた
                if not self._asking(sid):
                    with self._lock:
                        self._put(sid, {**self._get(sid), "resume": False})
                    await self._resume(sid)
            elif self._take(sid, rec["card_id"], "connected"):
                await self._resume(sid)
        return connected

    def _asking(self, sid: str) -> bool:
        """質問カードの答え待ちか（CLI は答えるまで止まっていて、続きの知らせを読まない）。"""
        live = self.svc.live.get(sid)
        return live is not None and bool(live.runner.waiting_question)

    def _notice(self, sid: str, text: str) -> None:
        self.svc.bus.emit(sid, {**ev.error("kaipoke_resume", text, retry=False), "level": "warn"})

    async def _resume(self, sid: str) -> None:
        session = self.svc.store.get_session(sid)
        if session is None or session.get("archived_at"):
            return
        if self._asking(sid):
            with self._lock:
                self._put(sid, {**self._get(sid), "resume": True})
            self._notice(sid, "カイポケにつながりました。先に質問へお答えください。その後に続きを始めます")
            return
        try:
            await self.svc._send_cli(session, self._resume_text(sid, self._get(sid)))
        except Exception:  # noqa: BLE001  ほかの相談が作業中・係が止まっている等。1 つの失敗で、ほかの会話を止めない
            self._notice(sid, "カイポケにはつながりましたが、続きを始められませんでした。続けるときは、もう一度お願いしてください")

    # ---------- 自分で流した送信の見回り ----------
    def watching(self, api: Api, sid: str, plan_id: str) -> Api:
        """反映に使う口。カイポケへ流した送信の番号を覚え、AI が話し終えた後も止まったことに気づけるようにする。"""
        def seen(job_id: str) -> None:
            row = {"job_id": job_id, "plan_id": str(plan_id), "at": self.svc.now().isoformat()}
            for _ in range(2):  # 送信はもう始まっている。覚えられなくても、反映の結果はそのまま返す
                try:
                    with self._lock:
                        rows = self.svc.store.get_setting(JOBS_PREFIX + sid)
                        rows = [r for r in rows if r["job_id"] != job_id] if isinstance(rows, list) else []
                        self.svc.store.set_setting(JOBS_PREFIX + sid, [*rows, row][-10:])
                    return
                except Exception as e:  # noqa: BLE001
                    log.error("送信 %s を見張れません（会話 %s・%s）", job_id, sid, type(e).__name__)
            try:
                self._notice(sid, "この送信は見張れません。どこまで送れたかは、カイポケ連携の画面で確かめてください")
            except Exception as e:  # noqa: BLE001
                log.error("送信 %s を見張れないことを、会話に書けません（会話 %s・%s）", job_id, sid, type(e).__name__)
        return _Watching(api, seen)  # type: ignore[return-value]

    def _watch_jobs(self) -> None:
        """流した送信が確認画面で止まっていたら、カードを出す（流していなければ何も読まない）。"""
        try:
            watched = {k: v for k, v in self.svc.store.list_settings(JOBS_PREFIX).items() if v}
            if not watched:
                return
            state = self._state()  # 先に連携の今を読む（backend は、これで終わった送信を片づける）
        except (ApiError, RkError):
            return
        for key, rows in watched.items():
            session = self.svc.store.get_session(key[len(JOBS_PREFIX):])
            for row in rows:
                if (session is not None and not session.get("archived_at")
                        and self.svc.now() - datetime.fromisoformat(row["at"]) <= WATCH_MAX):
                    try:
                        job = job_status(self.svc.api_factory(None, None), row["job_id"]) or {}
                    except (ApiError, RkError):
                        continue
                    if job.get("status") in ("pending", "running"):
                        continue
                    rec = self._get(session["id"])
                    known = (rec.get("job_id"), *(rec.get("done") or []))
                    if is_stopped_by_check(job) and row["job_id"] not in known:
                        self.open(session, needed(state, "send"), plan_id=row["plan_id"], job_id=row["job_id"])
                with self._lock:
                    left = self.svc.store.get_setting(key) or []
                    self.svc.store.set_setting(key, [r for r in left if r != row])

    def _resume_text(self, sid: str, rec: dict) -> str:
        job = rec.get("job_id")
        stopped_ja = "途中で止まった送信があります。前のシートは送り直さないでください。"
        read_job = (f"python -m rk.ops.kaipoke_read diff --week-start <月曜> --job {job} --out <案> で読む案を作り、"
                    "rk plan submit で了承を取ってから、送れた分・送れていない分・人が確かめる分を分けて伝えてください。")
        if (sid in self._halted or rec.get("superseded")
                or rec.get("request_seq") != self.svc.store.last_event_seq(sid, "user.message")):
            return (f"{HEAD}カイポケにつながりました。待っている間に、新しい依頼・答え・［止める］のどれかがありました。それに従ってください"
                    f"（「やめる」「送らない」なら、始めずにそう答える）。{NEW_PLAN_JA}。"
                    + (f"\n{stopped_ja}確かめるときは、{read_job}" if job else ""))
        head = f"{HEAD}カイポケにつながりました。前の依頼の続きを始めてください。\n"
        plan = self.svc.store.get_plan_by_id(rec["plan_id"]) if rec.get("plan_id") else None
        latest = self.svc.store.latest_plan(sid)
        if plan is not None and latest is not None and latest["id"] != plan["id"]:
            plan = None  # 待っている間に新しい案が出た。前の案の続きは勧めない
        if rec.get("read") and plan is not None:
            return head + (f"{stopped_ja}（{job}）\n" if job else "") + (
                f"カイポケを読む了承（案 {plan['version']}）は、このまま 1 回だけ使えます。同じ plan.json のまま "
                f"rk apply <案 {plan['version']} の plan.json> --approved {rec['read']} を実行してください。"
                "ほかの週・ほかの種類・もう一度読むときは、読む案を出して新しい了承を取ってください。")
        if job and not self._same_request(sid, rec.get("plan_id")):
            return head + stopped_ja + read_job + f"{NEW_PLAN_JA}。"
        if job:
            return head + (
                "途中で止まった送信があります。前のシートは送り直さないでください。"
                f"python -m rk.ops.kaipoke recheck --job {rec['job_id']} を 1 回だけ実行し、送れた分・送れていない分・"
                "人が確かめる分を分けて伝えてください。残りを送るときは、読み直した差分シートで新しい案を作り、"
                "rk plan submit でもう一度了承を取ってください。")
        if rec.get("approval") and plan is not None:
            return head + (
                f"案 {plan['version']} の承認番号 {rec['approval']} はまだ使っていません。同じ plan.json のまま "
                f"rk apply <案 {plan['version']} の plan.json> --approved {rec['approval']} を実行してください。"
                "中継がカイポケを読み直し（1〜2 分）、了承された中身と同じならそのまま続けます。"
                "違うとき・期限が切れたとき・同じかを比べられないとき（取り込みで入れ替える日がある）は断るので、"
                "返ってきた内容で新しい案を作り、rk plan submit でもう一度了承を取ってください。")
        if plan is not None:
            done, total = rec.get("progress") or [0, 0]
            how = (f"{total} 件のうち {done} 件を済ませたところで止まりました（残りの {total - done} 件は始めていません。"
                   "済んだ分はやり直さないでください）" if done else "書き始める前に止まりました（何も書いていません）")
            return head + (
                f"案 {plan['version']} は、{how}。"
                "python -m rk.ops.kaipoke recheck を 1 回だけ実行して読み直し、返ってきた内容で新しい案を作って、"
                "rk plan submit でもう一度了承を取ってください。")
        return head + ("カイポケを読む案を出すところだったなら、その案をもう一度 rk plan submit してください。"
                       "送信・取り込みの案を出すところだったなら、先に読む案でカイポケを読み直してください。"
                       "読み取りや差分は、はじめから取り直してください。")

    # ---------- 了承を求める前 ----------
    def before_submit(self, session: dict, plan: dict) -> None:
        """案を画面に出す前。止まっていれば了承を求めずにカードを出す（了承だけ取って動かない、をなくす）。"""
        purpose = plan_purpose(plan)
        if purpose and len({op.get("op") for op in plan.get("ops") or [] if isinstance(op, dict)}) > 1:
            raise Refused("カイポケへ行く案は、1 種類の操作だけにします（読む・送る・取り込むを、ほかの操作と混ぜない）。"
                          "案を分けて、1 つずつ了承を取ってください", 422)
        read_op(plan)  # 読む案の形
        if kaipoke_ops(plan):
            self._gate(purpose or "read", lambda info: HumanCheckNeeded(self.open(session, info)))

    def _last_approval(self, sid: str) -> int:
        return self.svc.store.last_event_seq(sid, "approval.result")

    def _same_request(self, sid: str, plan_id: str | None) -> bool:
        """その案が今も最新で、了承した後に新しい依頼（人の文）が来ておらず、人が止めてもいないか。"""
        if sid in self._halted:
            return False
        latest = self.svc.store.latest_plan(sid)
        if latest is None or str(latest["id"]) != str(plan_id):
            return False
        since = max(self.svc.store.last_event_seq(sid, "user.message"), self._get(sid).get("stopped") or 0)
        return any(e["type"] == "approval.result" and e.get("kind") == "apply" and e.get("decision") == "approve"
                   and e.get("version") == latest["version"] for e in self.svc.store.list_events(sid, after=since))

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
        if sid in self._halted:
            raise Refused(f"［止める］が押されたので、読んでいません。{NEW_PLAN_JA}", 409)
        # ここで止まれば、まだ読んでいない。番号も、もう 1 回の分も使わない
        job = op.get("job_id")  # 途中で止まった送信を確かめるための読み取り
        self._gate("read", lambda info: HumanCheckNeeded(
            self.open(session, info, plan_id=prow["id"], read=code, job_id=job)))
        with self._lock:
            rec = self._get(sid)
            if again:
                if rec.get("read") != code:
                    raise Refused("止まった後にもう一度読めるのは 1 回だけです。読む案を出して、新しい了承を取ってください", 409)
            elif not self.svc.store.consume_approval(code, self.svc.now()):
                raise Refused("その承認番号はもう使われています（読めるのは 1 回だけです）", 409)
            # 覚えていた続きは、ここで使い切る。もう 1 回の分は、読んでいる途中で止まったときだけ残す
            done = [*(rec.get("read_done") or []), *([code] if again else [])][-20:]
            self._put(sid, {**rec, **FORGET, "job_id": rec.get("job_id"), "read_done": done})
        self._close_card(sid, rec)
        self.svc.store.set_plan_status(prow["id"], "applying")

        def stopped(info: dict) -> HumanCheckNeeded:
            left = code not in (self._get(sid).get("read_done") or [])
            return HumanCheckNeeded(self.open(
                session, info, **({"plan_id": prow["id"], "read": code, "job_id": job} if left else {})))

        try:
            res = self._robot_read(session, "kaipoke-read", f"{op['read']} {op['week_start']}", "read",
                                   lambda api: run_read(api, op), stopped, sent=bool(job))
        except Exception:
            self.svc.store.set_plan_status(prow["id"], "failed")
            raise
        self.svc.store.set_plan_status(prow["id"], "applied")
        with self._lock:
            rec = self._get(sid)
            if job:  # 止まった送信は、これで確かめ終わった（記録が無くても覚える）
                done = rec.get("done") or []
                self._put(sid, {**rec, "job_id": None if rec.get("job_id") == job else rec.get("job_id"),
                                "done": done if job in done else [*done, job][-20:]})
        return {**res, "next": "要点を見せてから、送信・取り込みは別の案で了承を取る（この了承では書けません）"}

    # ---------- 続ける前の読み直し ----------
    def before_apply(self, session: dict, plan: dict, code: str, sha: str) -> None:
        """反映の直前（承認番号を使う前）。止まっていれば番号を使わずに待ち、続きなら読み直して比べる。"""
        ops = kaipoke_ops(plan)
        if not ops:
            return
        sid = session["id"]
        rec = self._get(sid)
        if code and code in (rec.get("spent") or []):
            raise Refused(f"この番号での読み直しは、もう行いました（1 回の停止に 1 回だけ）。{NEW_PLAN_JA}", 409)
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

        if paused and not self._same_request(sid, prow["id"]):
            self.supersede(session)
            raise Refused(f"待っている間に新しい依頼が来ています。新しい依頼に従ってください。{NEW_PLAN_JA}", 409)
        self._gate(work, stopped)
        if not paused:
            return
        with self._lock:  # 動かす前に使い切る。同時に来ても、失敗しても、読み直しは 1 回の停止に 1 回だけ
            now = self._get(sid)
            if now.get("approval") != code:
                raise Refused(f"この番号での読み直しは、もう始めています。{NEW_PLAN_JA}", 409)
            self._put(sid, {**now, **FORGET, "spent": [*(now.get("spent") or []), code][-20:]})
        self._close_card(sid, now)
        try:
            res = self._recheck(session, plan, None, stopped)
        except Refused:  # 読めなかった。確かめないまま送らないよう、番号も終わりにする
            if self._void(session, prow["id"]):
                self._notice(sid, VOIDED_JA)
            raise
        if res["same"] and expired is None and self._same_request(sid, prow["id"]):
            return
        reasons = "・".join(w for o in res["ops"] for w in o.get("why") or [])
        why = (f"カイポケを読み直しました。{reasons or '了承された中身と違いました'}。" if not res["same"]
               else "待っている間に、了承の期限が切れました。" if expired is not None
               else "読み直している間に、新しい依頼が来ました。")
        if self._void(session, prow["id"]):
            self._notice(sid, VOIDED_JA)
        raise Refused(f"{why}まだ何も書いていません。下の読み直した内容で新しい案を作り、rk plan submit で"
                      f"もう一度了承を取ってください\n{json.dumps(res, ensure_ascii=False, default=str)}", 409)

    def _close_card(self, sid: str, rec: dict) -> None:
        """続ける前に、待っているカードを済みにする。その間に人がやめていたら（ほかで閉じられたら）続けない。"""
        if rec.get("state") == "open" and not self._take(sid, rec["card_id"], "connected"):
            raise Refused(f"この確認は、もう待っていません。{NEW_PLAN_JA}", 409)

    def before_write(self, session: dict, plan: dict, prow: dict) -> None:
        """書く直前（番号を使い、バックアップも取った後）。了承の後に人が何か伝えた・止めたなら、始めない。"""
        purpose = plan_purpose(plan)
        if not purpose:
            return
        with self._lock:
            if self._same_request(session["id"], prow["id"]):
                self._writing[session["id"]] = purpose
                return
        self.svc.store.set_plan_status(prow["id"], "stale")
        self.svc.bus.emit(session["id"], self.svc._plan_event(session, self.svc.store.get_plan_by_id(prow["id"])))
        self._notice(session["id"], VOIDED_JA)
        yet = "まだ何も送っていません" if purpose == "send" else "まだ何も書いていません"
        raise Refused(f"了承の後に、新しい依頼か［止める］があったので、始めていません（{yet}）。それに従ってください。{NEW_PLAN_JA}", 409)

    def wrote(self, session: dict) -> None:
        """書き終わった（失敗しても）。"""
        self._writing.pop(session["id"], None)

    def recheck(self, session: dict, job_id: str | None) -> dict:
        """承認番号を使った後に止まったものの読み直し。この相談で了承された案の範囲を、1 回の停止につき 1 回だけ。"""
        sid = session["id"]
        rec = self._get(sid)
        plan = self.svc.store.get_plan_by_id(rec["plan_id"]) if rec.get("plan_id") else None
        only_once = Refused("読み直しができるのは、この相談で送っている途中に止まったときだけです（1 回だけ）", 403)
        if plan is None or rec.get("approval") or rec.get("read") or rec.get("job_id") != job_id:
            raise only_once
        if not self._same_request(sid, plan["id"]):
            how = f" --job {job_id}" if job_id else ""
            raise Refused("新しい依頼の後なので、カイポケを読むには新しい了承が要ります。"
                          f"python -m rk.ops.kaipoke_read diff --week-start <月曜>{how} --out <案> で読む案を作り、"
                          "rk plan submit で出してください", 403)

        def stopped(info: dict) -> HumanCheckNeeded:
            return HumanCheckNeeded(self.open(session, info, plan_id=plan["id"], job_id=job_id))

        self._gate("send", stopped)
        with self._lock:  # 動かす前に使い切る（確認画面で止まったときだけ、open が戻す）
            now = self._get(sid)
            if now.get("plan_id") != rec["plan_id"] or now.get("job_id") != job_id:
                raise only_once
            self._put(sid, {**now, **FORGET, "done": [*(now.get("done") or []), *([job_id] if job_id else [])][-20:]})
        self._close_card(sid, now)
        return self._recheck(session, plan["plan_json"], job_id, stopped,
                             sent=bool(job_id or (rec.get("progress") or [0])[0]))

    def _recheck(self, session: dict, plan: dict, job_id: str | None, stopped: Any, *, sent: bool = False) -> dict:
        return self._robot_read(session, "kaipoke-recheck", f"job={job_id or '-'}", "send",
                                lambda api: recheck_plan(api, plan, job_id), stopped, sent=sent)

    def _robot_read(self, session: dict, kind: str, target: str, work: str, fn: Callable[[Api], dict],
                    stopped: Callable[[dict], HumanCheckNeeded], *, sent: bool = False) -> dict:
        """sent = 止まる前に送信を始めていた（読めなくても「何も書いていない」とは言えない）。"""
        self.svc.progress(session, "カイポケを読んでいます（1〜2 分）")
        t0 = self.svc.now()
        status = 0
        self._reading.add(session["id"])
        try:
            res = fn(self._robot_api())
            status = 200
            return res
        except Exception as e:  # noqa: BLE001  読み直せないときは、書かずに止める
            status = e.status if isinstance(e, ApiError) else 0
            state = self._state()
            if state["blocked"] or state["active"]:
                raise stopped(needed(state, work)) from None
            why = (e.body.get("detail") if isinstance(e, ApiError) and isinstance(e.body, dict)
                   else str(e) if isinstance(e, RkError) else None)
            what = ("カイポケを読めませんでした。前の送信で送れた行があるかもしれません" if sent
                    else "カイポケを読めなかったので、まだ何も書いていません")
            raise Refused(f"{what}（{why or type(e).__name__}）。試し直さず、管理者に伝えてください", 409) from None
        finally:
            self._reading.discard(session["id"])
            ms = int((self.svc.now() - t0).total_seconds() * 1000)
            self.svc.record_tool_call(session, kind, target, status, ms)
