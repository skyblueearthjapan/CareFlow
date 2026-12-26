"""中継の中身（会話の管理・案・承認・反映）。公開口（relay.public）と内側口（relay.checkpoint）から呼ぶ。

async のもの = 画面から（CLI と話す）。同期のもの = 内側口から（スレッドで動く: DB・backend・rk の部品）。
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from rk import RkError
from rk.applyrun import BASIS_CHANGED, apply_plan, check_basis, undo_run
from rk.backup import recent_backup
from rk.opsbase import Api
from rk.plan import check_plan, not_undoable_ops, readiness_errors
from rk.report import render_html

from relay import approvals
from relay import events as ev
from relay import models
from relay.approvals import Refused, plan_sha256
from relay.auth import User
from relay.bus import EventBus
from relay.config import RelayConfig
from relay.engines import PROVIDERS as ENGINE_PROVIDERS, EngineAdmin, seat_key
from relay.execs import BackupTaker, SqlExecutor, rk_config
from relay.kaipoke_wait import KaipokeWaits, plan_purpose
from relay.normalize import ClaudeNormalizer
from relay.runner import (AgentSession, ClaudeSession, RunnerSession, claude_argv, claude_env,
                          write_session_files)
from relay.retention import DISK_BLOCK_JA, disk_status
from relay.screen_context import context_line
from relay.store import Store
from relay import codex_config as cx
from relay.codex_session import CodexRunnerSession, CodexSession, StartRefused, codex_env
from relay.watch import Watcher

#: 持ち主がその AI にサインインしていないとき（画面は ⚙ を開くボタンを添える・error code=signin）
SIGNIN_JA = {"codex": "ChatGPT にサインインすると、相談を始められます",
             "claude": "Claude にサインインすると、相談を始められます"}
#: 割り当てられた（ほかの人の）席がサインインしていないとき（画面: error code=seat_signin）
SEAT_SIGNIN_JA = "使う AI の席がサインインしていません。管理者に連絡してください"

#: AI の席の割り当て（agent.settings・PO 2026-10-13）。seat_assignment:<user id> = 席の持ち主の user id
ASSIGN_PREFIX = "seat_assignment:"
DEFAULT_SEAT_OWNER = "default_seat_owner_user_id"
#: 相談ごとに、始めたときの席（続きは同じ席で）。session_seat:<session id> = 席の持ち主の user id
SESSION_SEAT_PREFIX = "session_seat:"

RunnerFactory = Callable[[dict, str, "str | None"], AgentSession]
ApiFactory = Callable[["str | None", "str | None"], Api]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def mem_available_mb() -> int | None:
    try:
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ln.startswith("MemAvailable:"):
                return int(ln.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def disk_probe(path: Path) -> dict | None:
    """データの置き場の空き（読めなければ None＝止めない）。"""
    try:
        return disk_status(path)
    except OSError:
        return None


def claude_runner_factory(cfg: RelayConfig) -> RunnerFactory:
    """direct: 中継のプロセスから claude / codex を直接起こす（手元の開発・試験だけ。本番・staging は runner）。"""
    def make(session: dict, rk_token: str, resume_id: str | None) -> AgentSession:
        sdir = cfg.sessions_dir / session["id"]
        home = cfg.cli_home
        cwd = str(cfg.agent_dir)
        if session.get("provider") == "codex":
            work = sdir / "work"
            (work / "scratch").mkdir(parents=True, exist_ok=True)
            env = codex_env(home=home, cwd=cwd, relay_url=cfg.internal_url, rk_token=rk_token, work_dir=str(work),
                            https_proxy=cfg.https_proxy)
            return CodexSession(cx.codex_argv(cfg.codex_bin), cwd, env, work_dir=str(work), resume_id=resume_id)
        files = write_session_files(sdir, home, cwd)
        env = claude_env(home=home, cwd=cwd, relay_url=cfg.internal_url, rk_token=rk_token,
                         work_dir=str(sdir / "work"), https_proxy=cfg.https_proxy)
        return ClaudeSession(claude_argv(cfg.claude_bin, files, resume_id), cwd, env,
                             ClaudeNormalizer(allowed_key_sources=cfg.allowed_key_sources, emit_commands=True))
    return make


def sandbox_runner_factory(cfg: RelayConfig) -> RunnerFactory:
    """runner: 箱の runner（unix ソケット）に spawn を頼む（設計 §1-2 A）。argv・環境・isolation.json は runner が作る。"""
    def make(session: dict, rk_token: str, resume_id: str | None) -> AgentSession:
        # 会話は割り当てられた席（RelayService.seat_for_session・既定は持ち主の席）で動かす。runner へは席の鍵だけを渡す
        key = seat_key(str(session.get("seat_user_id") or session["user_id"]))
        if session.get("provider") == "codex":
            # モデルは thread/start で渡す（model/list で選んでから）。spawn の model は runner の形の確かめ用
            spawn = {"session_id": session["id"], "provider": "codex", "model": models.SOL_BASELINE,
                     "relay_token": rk_token, "user_key": key}
            if resume_id:
                spawn["resume_id"] = resume_id
            work = f"{cfg.runner_sessions_dir.rstrip('/')}/{session['id']}/work"
            return CodexRunnerSession(cfg.runner_socket, spawn, cwd=cfg.runner_agent_dir, work_dir=work,
                                      resume_id=resume_id)
        spawn: dict[str, Any] = {"session_id": session["id"], "provider": "claude",
                                 "model": models.claude_model_arg(), "relay_token": rk_token, "user_key": key}
        if resume_id:
            spawn["resume_id"] = resume_id
        return RunnerSession(cfg.runner_socket, spawn,
                             ClaudeNormalizer(allowed_key_sources=cfg.allowed_key_sources, emit_commands=True))
    return make


def default_runner_factory(cfg: RelayConfig) -> RunnerFactory:
    return sandbox_runner_factory(cfg) if cfg.launch == "runner" else claude_runner_factory(cfg)


@dataclass
class Live:
    runner: AgentSession
    token: str
    user_id: str = ""
    task: asyncio.Task | None = None
    last_active: float = field(default_factory=time.monotonic)
    last_send: float = 0.0
    closing: bool = False
    watcher: Watcher = field(default_factory=Watcher)


class RelayService:
    def __init__(self, cfg: RelayConfig, store: Store, *, runner_factory: RunnerFactory | None = None,
                 api_factory: ApiFactory | None = None, sql: SqlExecutor | None = None,
                 backup: BackupTaker | None = None, now: Callable[[], datetime] = utcnow,
                 mem_mb: Callable[[], int | None] = mem_available_mb,
                 disk: Callable[[], dict | None] | None = None):
        self.cfg = cfg
        self.store = store
        self.bus = EventBus(store)
        self.rk_cfg = rk_config(cfg)
        self.runner_factory = runner_factory or default_runner_factory(cfg)
        if api_factory is None:
            from relay.execs import backend_api
            api_factory = lambda approval, approver: backend_api(cfg, approval, approver)  # noqa: E731
        self.api_factory = api_factory
        self.sql = sql
        self.backup_taker = backup
        self.now = now
        self.mem_mb = mem_mb
        self.disk = disk or (lambda: disk_probe(cfg.data_dir))
        self.live: dict[str, Live] = {}
        self._tokens: dict[str, str] = {}
        self._sends: dict[str, collections.deque] = {}
        self._apply_lock = threading.Lock()
        #: 最後に会話を始めたときに分かったログインの様子（user id → provider → {state, plan, at}）。トークンは持たない
        self.login_state: dict[str, dict[str, dict]] = {}
        #: AI のつなぎ先の管理（画面からのサインイン・人ごとの席）。runner の無い手元では使えない（状態は unknown）
        self.engines = EngineAdmin(cfg.runner_socket if cfg.launch == "runner" else "")
        self._login_starts: dict[str, collections.deque] = {}
        #: サインインを始めて、まだ「終わった」を記録していない人（user id）
        self._login_open: set[str] = set()
        #: 前の共有のログインを持ち主の席へ移す確かめが済んだか（runner に届くまで、使われるたびに試す）
        self._legacy_done = False
        #: カイポケの確認を人に渡して待つ係（カード・つながった知らせ・続ける前の読み直し）
        self.kaipoke = KaipokeWaits(self)

    # ================= 会話（画面から） =================
    def create_session(self, user: User, title: str = "", provider: str | None = None) -> dict:
        prov = provider or self.default_provider(user)[0]
        if prov not in self.cfg.providers:
            raise Refused("その AI はいま使えません", 400)
        self._disk_guard()
        model = models.SOL_BASELINE if prov == "codex" else models.claude_model_arg()
        return self.store.create_session(user.id, title=title[:80], provider=prov, model=model)

    def engine_info(self, user: User) -> dict:
        """画面用: その人の既定の AI と、その人の各 AI のログインの様子（トークンは出さない）。"""
        mine = self.login_state.get(str(user.id), {})
        info = {"default_provider": self.default_provider(user)[0], "providers": list(self.cfg.providers),
                "login": {p: dict(v) for p, v in mine.items()}}
        d = self.disk()
        if d is not None:  # パスは出さない。画面は warning（日本語）をそのまま出せる
            info["disk"] = {"free_gb": d["free_gb"], "low": d["low"], "blocked": d["blocked"],
                            "warning": DISK_BLOCK_JA if d["blocked"] else d["warning"]}
        return info

    @staticmethod
    def _user_default_key(user_id: str) -> str:
        return f"default_provider:{user_id}"

    def _setting(self, key: str) -> Any:
        try:
            return self.store.get_setting(key)
        except Exception:  # noqa: BLE001  設定の表がまだ無い（migration 前）でも会話は始められる
            return None

    def default_provider(self, user: User | None = None) -> tuple[str, str]:
        """新しい相談の既定の AI と、その出どころ。user = その人が ⚙ で選んだもの（agent.settings の
        default_provider:<user id>）→ setting = 全体の既定（default_provider）→ env = AGENT_DEFAULT_PROVIDER。"""
        if user is not None:
            v = self._setting(self._user_default_key(str(user.id)))
            if v in self.cfg.providers:
                return v, "user"
        v = self._setting("default_provider")
        if v in self.cfg.providers:
            return v, "setting"
        return self.cfg.default_provider, "env"

    # ================= AI のつなぎ先（人ごとの席・画面から） =================
    def _audit(self, user_id: str | None, action: str, provider: str | None = None, detail: str = "") -> None:
        try:
            self.store.add_admin_event(user_id or "-", action, provider, detail)
        except Exception:  # noqa: BLE001  記録に失敗しても操作は止めない
            pass

    def legacy_owner(self) -> str:
        """前の共有のログインの持ち主（AGENT_LEGACY_OWNER_USER_ID → agent.settings の legacy_owner_user_id）。"""
        v = self.cfg.legacy_owner_user_id or self._setting("legacy_owner_user_id")
        return str(v).strip() if v else ""

    async def adopt_legacy_seat(self) -> list[str]:
        """前の共有のログイン（箱の /home/agent/.codex・.claude）を持ち主の席へ移す（席が空のときだけ・1 回きり）。
        runner に届かないときは、次に使われたときにまた試す。"""
        if self._legacy_done:
            return []
        owner = self.legacy_owner()
        if not owner or not self.engines.available:
            self._legacy_done = True
            return []
        try:
            moved = await self.engines.adopt_legacy(seat_key(owner))
        except Refused:
            return []
        self._legacy_done = True
        if moved:
            self._audit(owner, "legacy_adopted", None, ",".join(moved))
        return moved

    async def engines_view(self, user: User) -> dict:
        """その人の AI のつなぎ先（その人の席のログインの様子・その人の既定の AI・その人のサインインの途中）。"""
        await self.adopt_legacy_seat()
        key = seat_key(str(user.id))
        provs = [p for p in ENGINE_PROVIDERS if p in self.cfg.providers]
        states = await asyncio.gather(*(self.engines.status(p, key) for p in provs))
        dp, src = self.default_provider(user)
        try:
            flow = await self.login_poll(user)
        except Refused:
            flow = None
        owner, seat_src = self.seat_owner_for(str(user.id))
        consult: dict[str, Any] = {"owner_is_me": owner == str(user.id), "source": seat_src, "name": None}
        if owner != str(user.id):
            consult["name"] = next((str(r.get("name") or "")[:60] for r in await self.admin_users(user)
                                    if str(r["id"]) == owner), None)
            consult["state"] = await self.engines.status(dp, seat_key(owner))
        return {"default_provider": dp, "default_source": src, "providers": provs, "consult_seat": consult,
                "can_sign_in": self.engines.available, "seat": "own", "can_view_seats": user.is_admin,
                "engines": {p: {"state": st} for p, st in zip(provs, states)},
                "login": flow if flow and flow.get("state") != "idle" else None}

    async def admin_users(self, user: User) -> list[dict]:
        """らく助の管理者（users の admin/manager）の [{id, name}]。名前は職員名かユーザー名。読めないときは自分だけ。"""
        rows: list[dict] = []
        if self.sql is not None:
            # 名前 = users.display_name（migration 0095）→ ログイン ID → メール。display_name がまだ無い・読めない
            # （agent_ro の列の権限は roles.sql を流し直すまで付かない）ときは、ログイン ID で読み直す
            base = ("select u.id::text as id, coalesce({name}, '') as name from users u "
                    "where u.role in ('admin', 'manager') and u.deleted_at is null order by 2 limit 50")
            for name in ("nullif(u.display_name, ''), u.username, u.email", "u.username, u.email"):
                try:
                    got = await asyncio.to_thread(self.sql.run, base.format(name=name))
                    rows = [r for r in got if isinstance(r, dict) and r.get("id")] if isinstance(got, list) else []
                    break
                except Exception:  # noqa: BLE001  読めなくても自分の分は出す
                    rows = []
        if not any(str(r["id"]) == str(user.id) for r in rows):
            rows.append({"id": str(user.id), "name": user.username or ""})
        return rows

    async def seats_view(self, user: User) -> dict:
        """管理者だけ: どの管理者がどの AI にサインインしているか（状態の語と名前だけ。AI のアカウントのメールは出さない）。
        名前はらく助の利用者（users・職員名）から。読めないときは自分だけ。"""
        if not user.is_admin:
            raise Refused("管理者だけが見られます", 403)
        rows = await self.admin_users(user)
        provs = [p for p in ENGINE_PROVIDERS if p in self.cfg.providers]
        out = []
        for r in rows:
            key = seat_key(str(r["id"]))
            states = await asyncio.gather(*(self.engines.status(p, key) for p in provs))
            out.append({"name": str(r.get("name") or "（名前なし）")[:60], "me": str(r["id"]) == str(user.id),
                        "engines": {p: {"state": st} for p, st in zip(provs, states)}})
        return {"providers": provs, "seats": out}

    # ================= AI の席の割り当て（だれがだれの席で相談するか・PO 2026-10-13） =================
    def default_seat_owner(self) -> str:
        """割り当ての無い人が使う席の持ち主: agent.settings の default_seat_owner_user_id →
        AGENT_LEGACY_OWNER_USER_ID（legacy_owner）。どちらも無ければ空（＝自分の席）。コードに user id は書かない。"""
        v = self._setting(DEFAULT_SEAT_OWNER)
        return str(v).strip() if v else self.legacy_owner()

    def seat_owner_for(self, user_id: str) -> tuple[str, str]:
        """その人がいま新しく相談を始めたら使う席の持ち主と、その出どころ（assigned / default / own）。"""
        v = self._setting(ASSIGN_PREFIX + str(user_id))
        if v:
            return str(v), "assigned"
        d = self.default_seat_owner()
        if d:
            return d, "default"
        return str(user_id), "own"

    def seat_for_session(self, session: dict) -> tuple[str, bool]:
        """相談の席の持ち主と、それが記録済みか。始めたときの席を session_seat:<id> に残し、続きは同じ席で。
        記録が無く、もう CLI の会話がある（割り当ての前に始めた）相談は、持ち主の席のまま。"""
        v = self._setting(SESSION_SEAT_PREFIX + str(session["id"]))
        if v:
            return str(v), True
        if session.get("cli_session_id"):
            return str(session["user_id"]), False
        return self.seat_owner_for(str(session["user_id"]))[0], False

    def _remember_session_seat(self, session: dict, owner: str) -> None:
        try:
            self.store.set_setting(SESSION_SEAT_PREFIX + str(session["id"]), owner, str(session["user_id"]))
        except Exception:  # noqa: BLE001  記録に失敗しても相談は止めない
            return
        self._audit(str(session["user_id"]), "session_seat", session.get("provider"),
                    f"session={session['id']} seat={owner}")

    async def _seat_columns(self, rows: list[dict], user: User) -> list[dict]:
        provs = [p for p in ENGINE_PROVIDERS if p in self.cfg.providers]
        out = []
        for r in rows:
            uid = str(r["id"])
            states = await asyncio.gather(*(self.engines.status(p, seat_key(uid)) for p in provs))
            st = dict(zip(provs, states))
            out.append({"owner_user_id": uid, "name": str(r.get("name") or "（名前なし）")[:60],
                        "me": uid == str(user.id), "engines": {p: {"state": v} for p, v in st.items()},
                        "signed_in": any(v == "ok" for v in st.values())})
        return out

    async def assignments_view(self, user: User) -> dict:
        """管理者だけ: 「AI の席の割り当て」の表。行 = 管理者・列 = 席（signed_in でない席は選べない）。"""
        if not user.is_admin:
            raise Refused("管理者だけが見られます", 403)
        rows = await self.admin_users(user)
        seats = await self._seat_columns(rows, user)
        by_owner = {s["owner_user_id"]: s for s in seats}
        out = []
        for r in rows:
            uid = str(r["id"])
            owner, src = self.seat_owner_for(uid)
            col = by_owner.get(owner)
            out.append({"user_id": uid, "name": str(r.get("name") or "（名前なし）")[:60], "me": uid == str(user.id),
                        "seat_owner_user_id": owner, "source": src, "seat_known": col is not None,
                        "seat_signed_in": bool(col and col["signed_in"])})
        return {"providers": [p for p in ENGINE_PROVIDERS if p in self.cfg.providers],
                "default_seat_owner_user_id": self.default_seat_owner() or None, "seats": seats, "rows": out}

    async def _check_seat_choice(self, user: User, owner: str, rows: list[dict]) -> None:
        if not any(str(r["id"]) == owner for r in rows):
            raise Refused("らく助の管理者の席から選んでください", 400)
        cols = await self._seat_columns([r for r in rows if str(r["id"]) == owner], user)
        if not cols or not cols[0]["signed_in"]:
            raise Refused("その席はまだサインインしていません。サインインした席から選んでください", 409)

    async def assign_seat(self, user: User, target_user_id: str, owner: str) -> dict:
        """1 人の割り当てを変える（押した時点で保存・その後に始める相談から効く）。admin_events に記録。"""
        if not user.is_admin:
            raise Refused("管理者だけが変えられます", 403)
        rows = await self.admin_users(user)
        target, owner = str(target_user_id or ""), str(owner or "")
        if not any(str(r["id"]) == target for r in rows):
            raise Refused("らく助の管理者を選んでください", 400)
        await self._check_seat_choice(user, owner, rows)
        before = self.seat_owner_for(target)[0]
        self.store.set_setting(ASSIGN_PREFIX + target, owner, user.id)
        self._audit(user.id, "seat_assign", None, f"user={target} seat={before}->{owner}")
        return await self.assignments_view(user)

    async def assign_seat_all(self, user: User, owner: str) -> dict:
        """全員（いまの管理者全員と、これから増える人の既定）を 1 つの席に。1 人ずつ admin_events に記録。"""
        if not user.is_admin:
            raise Refused("管理者だけが変えられます", 403)
        rows = await self.admin_users(user)
        owner = str(owner or "")
        await self._check_seat_choice(user, owner, rows)
        for r in rows:
            target = str(r["id"])
            before = self.seat_owner_for(target)[0]
            self.store.set_setting(ASSIGN_PREFIX + target, owner, user.id)
            self._audit(user.id, "seat_assign", None, f"user={target} seat={before}->{owner} all")
        before_default = self.default_seat_owner() or "-"
        self.store.set_setting(DEFAULT_SEAT_OWNER, owner, user.id)
        self._audit(user.id, "seat_assign_all", None, f"default={before_default}->{owner} n={len(rows)}")
        return await self.assignments_view(user)

    def _check_provider(self, provider: str) -> None:
        if provider not in ENGINE_PROVIDERS or provider not in self.cfg.providers:
            raise Refused("その AI はありません", 404)

    async def login_start(self, user: User, provider: str) -> dict:
        self._check_provider(provider)
        await self.adopt_legacy_seat()  # 持ち主の古いログインを席へ移してから（先にサインインすると移さない）
        q = self._login_starts.setdefault(user.id, collections.deque())
        t = time.monotonic()
        while q and t - q[0] > 900:
            q.popleft()
        if len(q) >= 5:
            raise Refused("サインインを何度も始めています。15 分ほどおいてから、もう一度どうぞ", 429)
        q.append(t)
        flow = await self.engines.login_start(provider, seat_key(str(user.id)))
        self._login_open.add(str(user.id))
        self._audit(user.id, "login_start", provider, flow["state"])
        await self._settle_login(user, flow)
        return flow

    async def login_poll(self, user: User) -> dict:
        flow = await self.engines.login_poll(seat_key(str(user.id)))
        await self._settle_login(user, flow)
        return flow

    async def _settle_login(self, user: User, flow: dict) -> None:
        """その人のサインインが終わった（できた・できなかった）ことを 1 回だけ記録し、「ログイン済み」を新しくする。"""
        uid = str(user.id)
        if uid not in self._login_open or flow.get("state") not in ("done", "failed", "timeout", "cancelled"):
            return
        self._login_open.discard(uid)
        prov = flow.get("provider")
        state = await self.engines.status(prov, seat_key(uid), fresh=True) if prov else "unknown"
        if flow["state"] == "done":
            # 前の「ログインが切れています」を忘れる（次の会話の始めでまた確かめる）
            self.login_state.get(uid, {}).pop(prov, None)
        self._audit(uid, "login_" + flow["state"], prov, state)

    async def login_input(self, user: User, code: str) -> dict:
        flow = await self.engines.login_input(code, seat_key(str(user.id)))
        self._audit(user.id, "login_code", flow.get("provider"), flow["state"])  # コードそのものは書かない
        await self._settle_login(user, flow)
        return flow

    async def login_cancel(self, user: User) -> dict:
        flow = await self.engines.login_cancel(seat_key(str(user.id)))
        self._audit(user.id, "login_cancel", flow.get("provider"))
        await self._settle_login(user, flow)
        return flow

    async def logout(self, user: User, provider: str) -> dict:
        self._check_provider(provider)
        await self.adopt_legacy_seat()
        r = await self.engines.logout(provider, seat_key(str(user.id)))
        if r["state"] == "missing":
            self.login_state.setdefault(str(user.id), {})[provider] = {
                "state": "missing", "plan": None, "at": self.now().isoformat()}
        self._audit(user.id, "logout", provider, f"ok={r['ok']} state={r['state']}")
        return r

    def set_default_provider(self, user: User, provider: str) -> dict:
        """その人の「新しい相談で使う AI」（ほかの人には効かない）。"""
        if provider not in ENGINE_PROVIDERS or provider not in self.cfg.providers:
            raise Refused("その AI は選べません", 400)
        before = self.default_provider(user)[0]
        self.store.set_setting(self._user_default_key(str(user.id)), provider, user.id)
        self._audit(user.id, "default_provider", provider, f"{before}->{provider}")
        return {"default_provider": provider, "default_source": "user"}

    async def _signin_guard(self, session: dict, owner: str | None = None) -> None:
        """会話を起こす前に、使う席（owner・既定は持ち主の席）がその AI にサインインしているかを確かめる（runner のときだけ）。
        自分の席なら、落ち着いた 1 行と ⚙ を開くボタン（画面: error code=signin）。割り当てられたほかの人の席なら
        「使う AI の席がサインインしていません。管理者に連絡してください」（code=seat_signin）。分からないときは止めない。"""
        if not self.engines.available or session.get("id") in self.live:
            return
        await self.adopt_legacy_seat()
        prov = session.get("provider") or "codex"
        if prov not in ENGINE_PROVIDERS:
            return
        owner = owner or str(session["user_id"])
        state = await self.engines.status(prov, seat_key(owner))
        if state != "missing":
            return
        if owner != str(session["user_id"]):
            self.bus.emit(session["id"], {**ev.error("seat_signin", SEAT_SIGNIN_JA, retry=False), "provider": prov})
            self.bus.emit(session["id"], ev.status("idle", "AI の席のサインインをお待ちしています"))
            raise Refused(SEAT_SIGNIN_JA, 409)
        msg = SIGNIN_JA[prov]
        self.bus.emit(session["id"], {**ev.error("signin", msg, retry=False), "provider": prov})
        self.bus.emit(session["id"], ev.status("idle", "サインインをお待ちしています"))
        raise Refused(msg, 409)

    def _disk_guard(self, session: dict | None = None) -> None:
        """空きが 5 GB 未満なら、新しい相談（まだ CLI の会話を持たないもの）を始めない。
        すでに会話のある相談の再開と、作業中のものは止めない。"""
        if session is not None and session.get("cli_session_id"):
            return
        d = self.disk()
        if d is not None and d["blocked"]:
            raise Refused(DISK_BLOCK_JA, 503)

    def plan_html(self, row: dict, size: str) -> str | None:
        """案の帳票 HTML を、保存してある案の JSON からそのつど作る（HTML は DB に残さない）。A3 は時間割のある案だけ。"""
        plan = row["plan_json"]
        cache = self.__dict__.setdefault("_html_cache", {})  # (plan_sha256, size) → HTML。小さく（直近 32 件）
        key = (row.get("plan_sha256"), size)
        if key in cache:
            return cache[key]
        if size == "a3" and not (plan.get("timelines") or plan.get("timeline")):
            return None
        try:
            html = render_html(plan, a3=True) if size == "a3" else render_html(plan)
        except (RkError, KeyError, TypeError, ValueError):
            if size == "a3":
                return None
            raise Refused("この案は帳票にできませんでした。案の作り直しを頼んでください", 422) from None
        if len(cache) >= 32:
            cache.pop(next(iter(cache)))
        cache[key] = html
        return html

    def owned_session(self, session_id: str, user: User) -> dict:
        s = self.store.get_session(session_id)
        if s is None or str(s["user_id"]) != str(user.id) or s.get("archived_at"):
            raise Refused("相談が見つかりません", 404)  # 他人の相談はあることも見せない（D8）
        return s

    def _rate_check(self, user: User) -> None:
        q = self._sends.setdefault(user.id, collections.deque())
        t = time.monotonic()
        while q and t - q[0] > 3600:
            q.popleft()
        if len(q) >= self.cfg.sends_per_hour:
            raise Refused("1 時間に送れる回数を超えました。少し時間をおいてください", 429)
        q.append(t)

    async def _ensure_live(self, session: dict) -> Live:
        live = self.live.get(session["id"])
        if live is not None and not live.closing:
            return live
        active = [lv for sid, lv in self.live.items() if not lv.closing]
        if len(active) >= self.cfg.max_cli:
            for sid, lv in list(self.live.items()):  # 待っていない CLI があれば先に終える
                if not lv.runner.busy and not lv.runner.waiting_question:
                    await self._close_live(sid)
                    break
            else:
                self.bus.emit(session["id"], ev.status("queued", "ほかの相談が作業中です。終わってから始めます"))
                raise Refused("ほかの相談が作業中です。終わってからもう一度送ってください", 409)
        self._disk_guard(session)
        owner, recorded = self.seat_for_session(session)
        await self._signin_guard(session, owner)
        mem = self.mem_mb()
        if mem is not None and mem < self.cfg.min_mem_mb:
            raise Refused("いまサーバーが混んでいます。少し時間をおいてください", 503)
        token = secrets.token_urlsafe(24)
        runner = self.runner_factory({**session, "seat_user_id": owner}, token, session.get("cli_session_id"))
        live = Live(runner=runner, token=token, user_id=str(session.get("user_id") or ""))
        self.live[session["id"]] = live
        self._tokens[token] = session["id"]
        self.bus.emit(session["id"], ev.status("starting"))
        try:
            await runner.start()
        except StartRefused as e:
            self._forget(session["id"], live)
            self._note_login(str(session.get("user_id") or ""), session.get("provider") or "", e.event.get("code"))
            if e.event.get("code") == "login":
                self.engines.forget(seat_key(owner))  # 次はまた確かめる
            self.record_tool_call(session, "start-refused", f"{e.event.get('code')}: {e.detail}", 0, 0)
            self.bus.emit(session["id"], e.event)
            self.bus.emit(session["id"], ev.status("error"))
            raise Refused(str(e.event.get("message")), 503) from None
        except RuntimeError:
            self._forget(session["id"], live)
            self.bus.emit(session["id"], ev.error("cli_start", "らく助の作業の係を起こせませんでした。少し時間をおいてください"))
            raise Refused("らく助の作業の係を起こせませんでした。少し時間をおいてください", 503) from None
        if not recorded:
            self._remember_session_seat(session, owner)  # 続きはこの席で（割り当てを変えても、この相談は変わらない）
        live.task = asyncio.create_task(self._pump(session["id"], live))
        return live

    async def _pump(self, session_id: str, live: Live) -> None:
        norm = getattr(live.runner, "norm", None)
        async for e in live.runner.events():
            if norm is not None:
                self.bus.set_turn(session_id, norm.turn_id)
            t = e.get("type")
            if t == "_meta":
                fields = {k: v for k, v in (("cli_session_id", e.get("cli_session_id")),
                                            ("resolved_model", e.get("model"))) if v}
                if fields:
                    self.store.update_session(session_id, **fields)
                if e.get("provider") == "codex":
                    self._note_login(live.user_id, "codex", "ok", e.get("plan_type"))
                    for fb in e.get("model_fallbacks") or []:
                        self.record_tool_call({"id": session_id}, "model-fallback", f"{fb.get('from')}->{fb.get('to')}", 0, 0)
                continue
            if t in ("_cmd", "_audit") or (t not in ("_abort", "_exit") and ev.is_internal(e)):
                if t == "_audit":
                    self.record_tool_call({"id": session_id}, "cx-approval",
                                          f"{e.get('kind')}:{e.get('why')}: {e.get('target')}",
                                          1 if e.get("decision") == "accept" else 0, 0)
                await self._watch(session_id, live, e)
                continue
            if t == "_abort":
                asyncio.create_task(self._close_live(session_id))
                continue
            if t == "_exit":
                if not live.closing and e.get("code") not in (0, None):
                    self.bus.emit(session_id, ev.error("cli_exit", "らく助の作業の係が止まりました。もう一度送ると続きから始めます"))
                continue
            live.last_active = time.monotonic()
            await self._watch(session_id, live, e)
            self.bus.emit(session_id, e)
            if t == "status":
                self.store.update_session(session_id, status=e["state"], last_active_at=self.now())
        self._forget(session_id, live)

    def _note_login(self, user_id: str, provider: str, code: str | None, plan: str | None = None) -> None:
        if not provider:
            return
        state = {"ok": "ok", "login": "missing", "auth_source": "not_subscription"}.get(code or "", None)
        if state is None:
            return
        self.login_state.setdefault(user_id, {})[provider] = {"state": state, "plan": plan,
                                                              "at": self.now().isoformat()}

    async def _watch(self, session_id: str, live: Live, e: dict) -> None:
        """脇道の見張り（relay.watch）。印は監査へ・最初は道案内・重い/重なったら止めて琥珀の 1 行。"""
        for act in live.watcher.observe(e):
            if act.kind == "log":
                self.record_tool_call({"id": session_id}, "watch", f"{act.flag}: {act.detail}", 0, 0)
            elif act.kind == "steer":
                try:
                    await live.runner.send(act.text)
                except RuntimeError:
                    pass
            elif act.kind == "stop":
                asyncio.create_task(live.runner.stop())
            elif act.kind == "card":
                self.bus.emit(session_id, {**ev.error("watch", act.text, retry=True), "level": "warn"})

    def _forget(self, session_id: str, live: Live) -> None:
        if self.live.get(session_id) is live:
            del self.live[session_id]
        self._tokens.pop(live.token, None)

    async def _close_live(self, session_id: str) -> None:
        live = self.live.get(session_id)
        if live is None:
            return
        live.closing = True
        try:
            await live.runner.close()
        finally:
            self._forget(session_id, live)

    async def send_message(self, session: dict, user: User, text: str, device: str = "pc",
                           plan_ref: int | None = None, context: dict | None = None) -> dict:
        """context = 確かめ済みの画面の文脈（relay.screen_context.validate_context）。そのターンの文の頭に 1 行付ける。"""
        text = (text or "").strip()
        if not text:
            raise Refused("空の相談は送れません", 400)
        if len(text) > 8000:
            raise Refused("長すぎます（8,000 字まで）", 400)
        if plan_ref is not None and self.store.get_plan(session["id"], plan_ref) is None:
            raise Refused("その案は見つかりません", 404)
        self._rate_check(user)
        msg = {"type": "user.message", "text": text, "user_id": user.id, "device": device}
        if plan_ref is not None:
            msg["plan_ref"] = plan_ref
        e = self.bus.emit(session["id"], msg)
        self.kaipoke.supersede(session)  # カイポケを待っている間の新しい依頼。前の了承の番号は、ここで使えなくする
        if session.get("title") in ("", "新しい相談"):
            self.store.update_session(session["id"], title=text.splitlines()[0][:40])
        cli_text = f"【案 {plan_ref} について】{text}" if plan_ref is not None else text
        if await self._answer_with_text(session, user, text, cli_text, device):
            return e or {}
        line = context_line(context)
        if line:
            cli_text = f"{line}\n{cli_text}"
        await self._send_cli(session, cli_text)
        return e or {}

    async def _answer_with_text(self, session: dict, user: User, text: str, cli_text: str, device: str) -> bool:
        """質問カードが答え待ちのとき、入力欄の文をそのカードへの答えにする。

        CLI は答えが来るまで止まっていて、追加の指示（steer）を読まない。答えにしないと会話が止まったままになる。
        画面のカードは最初の問いだけを出すので、ボタンと同じく最初の問いにだけ答える。
        画面に見せる答えは入力した文（text）、CLI へは案の番号つきの文（cli_text）。
        """
        live = self.live.get(session["id"])
        if live is None or not live.runner.waiting_question:
            return False
        open_q = live.runner.open_question()
        if open_q is None or not open_q[1]:
            return False
        qid, keys = open_q
        try:
            await live.runner.answer(qid, {keys[0]: cli_text})
        except (KeyError, ValueError):
            return False
        live.last_send = live.last_active = time.monotonic()
        self.store.update_session(session["id"], last_active_at=self.now())
        self.bus.emit(session["id"], {"type": "question.answered", "question_id": qid, "answers": {keys[0]: text},
                                      "user_id": user.id, "device": device, "typed": True})
        return True

    async def _send_cli(self, session: dict, text: str) -> None:
        live = await self._ensure_live(session)
        live.last_send = live.last_active = time.monotonic()
        self.store.update_session(session["id"], last_active_at=self.now())
        await live.runner.send(text)

    async def answer(self, session: dict, user: User, question_id: str, answers: dict | str,
                     device: str = "pc") -> None:
        live = self.live.get(session["id"])
        if live is None:
            raise Refused("この質問はもう閉じています", 409)
        self.kaipoke.answered(session, answers)  # 「やめる」なら、AI が動き出す前に、カイポケの前の番号を使えなくする
        try:
            await live.runner.answer(question_id, answers)
        except KeyError:
            raise Refused("この質問はもう答えてあります（ほかの端末で答えた可能性があります）", 409) from None
        except ValueError as e:
            raise Refused(str(e), 400) from None
        live.last_active = time.monotonic()
        norm = answers if isinstance(answers, dict) else {"": answers}
        self.bus.emit(session["id"], {"type": "question.answered", "question_id": question_id,
                                      "answers": {str(k): str(v) for k, v in norm.items()},
                                      "user_id": user.id, "device": device})

    async def stop(self, session: dict) -> None:
        try:
            self.kaipoke.stop_pressed(session)
        finally:  # 番号の片づけに失敗しても、AI は必ず止める
            live = self.live.get(session["id"])
            if live is not None:
                await live.runner.stop()

    async def sweep(self) -> None:
        """アイドル 20 分で終える（質問の答え待ちは数えない）・1 ターン 15 分で止める。"""
        t = time.monotonic()
        for sid, live in list(self.live.items()):
            r = live.runner
            if r.busy and live.last_send and t - live.last_send > self.cfg.turn_timeout and not r.waiting_question:
                await r.stop()
                self.bus.emit(sid, ev.error("turn_timeout", "時間がかかりすぎたので止めました", retry=True))
            elif not r.busy and not r.waiting_question and t - live.last_active > self.cfg.idle_seconds:
                await self._close_live(sid)
        await self.kaipoke.check()

    async def shutdown(self) -> None:
        for sid in list(self.live):
            await self._close_live(sid)

    # ================= 案の承認（画面から） =================
    def _plan_for_approval(self, session: dict, version: int) -> dict:
        p = self.store.get_plan(session["id"], version)
        if p is None:
            raise Refused("案が見つかりません", 404)
        latest = self.store.latest_plan(session["id"])
        if latest is None or latest["id"] != p["id"]:
            raise Refused("この案より新しい案があります。新しい案を見てください", 409)
        return p

    async def approve_plan(self, session: dict, user: User, version: int, device: str = "pc") -> dict:
        p = self._plan_for_approval(session, version)
        if p["status"] not in ("draft", "approved"):
            raise Refused(f"この案は「{p['status']}」なので承認できません", 409)
        if not p["check_result"].get("ready", False):
            raise Refused("まだ反映できない案です（決めていないことがあります）", 409)
        self.store.set_plan_status(p["id"], "approved")
        ap = approvals.issue(self.store, session=session, user_id=user.id, kind="apply", sha=p["plan_sha256"],
                             now=self.now(), ttl_seconds=self.cfg.approval_ttl, plan=p, device=device)
        self.bus.emit(session["id"], {"type": "approval.result", "version": p["version"], "kind": "apply",
                                      "decision": "approve", "user_id": user.id, "device": device,
                                      "expires_at": ap["expires_at"].isoformat()})
        self.kaipoke.approved(session)
        who = user.username or "管理者"
        code = ap["id"]
        if plan_purpose(p["plan_json"]) == "read":
            self.bus.emit(session["id"], ev.status("working", "カイポケを読んでいます（1〜2 分）"))
            await self._send_cli(session, (
                f"【らく助の画面から】{who}さんが、カイポケを読むことを了承しました（案 {p['version']}・{p['title']}）。"
                f"承認番号 {code} で読んでください。\n"
                f"rk apply <案 {p['version']} として rk plan submit した plan.json> --approved {code} で読み、"
                "結果の要点（件数・らく助で調整した訪問で置き換わるもの・気になる行）を見せてください。"
                "この了承では読むだけです。送信・取り込みは、別の案で了承を取ってください。"))
            return {"approval_id": code, "expires_at": ap["expires_at"].isoformat(), "version": p["version"]}
        self.bus.emit(session["id"], ev.status("applying", "反映しています"))
        await self._send_cli(session, (
            f"【らく助の画面から】{who}さんが案 {p['version']}（{p['title']}）で反映すると決めました。"
            f"承認番号 {code} で反映してください。\n"
            f"rk apply <案 {p['version']} として rk plan submit した plan.json> --approved {code} で反映し、"
            "rk verify で確かめて、結果を報告してください。"))
        return {"approval_id": code, "expires_at": ap["expires_at"].isoformat(), "version": p["version"]}

    async def reject_plan(self, session: dict, user: User, version: int, device: str = "pc") -> None:
        p = self._plan_for_approval(session, version)
        if p["status"] not in ("draft", "approved"):
            raise Refused(f"この案は「{p['status']}」です", 409)
        self.store.set_plan_status(p["id"], "rejected")
        self.store.replace_open_approvals(session["id"], "apply", p["id"], None)
        self.bus.emit(session["id"], {"type": "approval.result", "version": p["version"], "kind": "apply",
                                      "decision": "reject", "user_id": user.id, "device": device})
        self.kaipoke.supersede(session)
        await self._send_cli(session, f"【らく助の画面から】{user.username or '管理者'}さんは案 {p['version']} を"
                                      "やめると決めました。反映しないでください（読む案なら、読まないでください）。")

    async def approve_undo(self, session: dict, user: User, run_id: str, device: str = "pc") -> dict:
        run = self.store.get_run(run_id)
        if run is None or run["session_id"] != session["id"]:
            raise Refused("反映の記録が見つかりません", 404)
        if run["status"] == "undone":
            raise Refused("この反映はもう元に戻してあります", 409)
        undo_plan = self._undo_plan(run_id)
        ap = approvals.issue(self.store, session=session, user_id=user.id, kind="undo", sha=plan_sha256(undo_plan),
                             now=self.now(), ttl_seconds=self.cfg.approval_ttl, target_run_id=run_id, device=device)
        self.bus.emit(session["id"], {"type": "approval.result", "version": 0, "kind": "undo", "decision": "approve",
                                      "user_id": user.id, "device": device, "run_id": run_id,
                                      "expires_at": ap["expires_at"].isoformat()})
        code = ap["id"]
        await self._send_cli(session, (
            f"【らく助の画面から】{user.username or '管理者'}さんが反映 {run_id} を元に戻すと決めました。"
            f"承認番号 {code} で元に戻してください。\nrk undo {run_id} --approved {code} で元に戻し、結果を報告してください。"))
        return {"approval_id": code, "expires_at": ap["expires_at"].isoformat()}

    # ================= 内側口（箱の rk から・同期） =================
    def session_for_token(self, token: str | None) -> dict:
        sid = self._tokens.get(token or "")
        s = self.store.get_session(sid) if sid else None
        if s is None:
            raise Refused("合言葉が違います（この会話は終わっています）", 401)
        return s

    def issue_rk_token(self, session_id: str) -> str:
        """試験・手元の確認用: 会話に合言葉を出す（ふだんは CLI を起こすときに出す）。"""
        token = secrets.token_urlsafe(24)
        self._tokens[token] = session_id
        return token

    def progress(self, session: dict, text: str) -> None:
        text = " ".join(str(text or "").split())[:80]
        if text:
            self.bus.emit(session["id"], {"type": "progress", "text": text})

    def submit_plan(self, session: dict, plan: Any) -> dict:
        if not isinstance(plan, dict):
            raise Refused("案は JSON のオブジェクトです", 400)
        errs = check_plan(plan)
        ready_errs = readiness_errors(plan)
        other = [e for e in errs if e not in ready_errs]
        if other:
            raise Refused("案に誤りがあります:\n  " + "\n  ".join(other), 422)
        blockers = [str(b) for b in plan.get("blockers") or [] if str(b).strip()] if ready_errs else []
        ready = not ready_errs
        self.kaipoke.before_submit(session, plan)  # 読む案の形と、連携の停止（止まっていれば了承を求めずカードを出す）
        row = self.store.add_plan(
            session["id"], kind=str(plan["kind"]), title=str(plan["title"]), plan_json=plan,
            plan_sha256=plan_sha256(plan), check_result={"errors": errs, "ready": ready, "blockers": blockers},
            basis_hash=(plan.get("source") or {}).get("basis_hash"))
        self.bus.emit(session["id"], self._plan_event(session, row))
        if ready:
            # 承認カード（画面のボタン）。承認番号はまだ無い（人が押した時に公開口で作る・設計 §3-1）
            self.bus.emit(session["id"], {"type": "approval.request", "kind": "apply", "version": row["version"],
                                          "plan_id": row["id"]})
            read = plan_purpose(plan) == "read"
            self.bus.emit(session["id"], ev.status("waiting_approval", "カイポケを読んでよいか、決めてください" if read else None))
        return {"plan_id": row["id"], "version": row["version"], "ready": ready, "blockers": blockers}

    def _plan_event(self, session: dict, row: dict) -> dict:
        plan = row["plan_json"]
        nu = not_undoable_ops(plan)
        base = f"/agent-relay/sessions/{session['id']}/plans/{row['version']}/html"
        urls = {"a4": base + "?size=a4"}
        if plan.get("timelines") or plan.get("timeline"):  # A3 の時間割（HTML は保存せず、開くたびに案の JSON から作る）
            urls["a3"] = base + "?size=a3"
        purpose = plan_purpose(plan)
        return {"type": "plan", "plan_id": row["id"], "version": row["version"], "title": row["title"],
                **({"purpose": purpose} if purpose else {}),
                "summary": [str(x) for x in (plan.get("summary") or [])][:5],
                "counts": {"ops": len(plan.get("ops") or []), "not_undoable": len(nu)},
                "undoable": not nu, "ready": row["check_result"].get("ready", False),
                "blockers": row["check_result"].get("blockers", []), "html_urls": urls, "status": row["status"]}

    def run_backup(self, session: dict, label: str) -> dict:
        if self.backup_taker is None:
            raise Refused("バックアップの係が用意されていません", 503)
        try:
            return self.backup_taker.take(label)
        except RkError as e:
            raise Refused(str(e), 500) from None

    def _ensure_backup(self, label: str) -> dict:
        rec = recent_backup(self.rk_cfg, now=self.now())
        if rec is not None:
            return rec
        if self.backup_taker is None:
            raise Refused("バックアップの係が用意されていないので反映できません", 503)
        return self.backup_taker.take(label)

    def _progress_cb(self, session_id: str, run_kind: str) -> Callable[[int, int, str, bool], None]:
        def cb(i: int, total: int, label: str, ok: bool) -> None:
            self.bus.emit(session_id, {"type": "run.progress", "run_kind": run_kind, "i": i + 1, "total": total,
                                       "label": label, "ok": ok})
        return cb

    def _store_run(self, session: dict, res: dict, *, kind: str, approval: dict, plan_row: dict | None,
                   started: datetime) -> None:
        run_dir = Path(res["run_dir"])
        log = []
        if (run_dir / "log.jsonl").exists():
            log = [json.loads(x) for x in (run_dir / "log.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        undo = None
        if (run_dir / "undo.json").exists():
            undo = json.loads((run_dir / "undo.json").read_text(encoding="utf-8"))
        public = {k: v for k, v in res.items() if k != "run_dir"}
        self.store.add_run(id=res["run_id"], session_id=session["id"], plan_id=plan_row["id"] if plan_row else None,
                           approval_id=approval["id"], kind=kind, backup_path=res.get("backup"),
                           status="ok" if res["ok"] else "stopped", log=log, undo=undo, result=public,
                           started_at=started, finished_at=self.now())
        self.store.set_approval_run(approval["id"], res["run_id"])

    def _run_event(self, kind: str, res: dict) -> dict:
        done = res["applied"] + (res.get("unknown") or 0)
        return {"type": "run.result", "run_kind": kind, "run_id": res["run_id"], "ok": res["ok"],
                "applied": res["applied"], "total": res["total"], "error": res.get("error"),
                "undoable": bool(done) and len(res.get("not_undoable") or []) < done, "backup": res.get("backup")}

    def apply(self, session: dict, plan: Any, code: str) -> dict:
        if not isinstance(plan, dict):
            raise Refused("案は JSON のオブジェクトです", 400)
        sha = plan_sha256(plan)
        if plan_purpose(plan) == "read":  # 読む了承は、書く道（apply_plan）に入れない
            return self.kaipoke.run_read(session, plan, code, sha)
        # カイポケへ行く案は、承認番号を使う前に連携の停止を見る。人が確認を通した後の続きなら、
        # カイポケを読み直して了承された中身と比べる（違えばここで断る）。承認の検査は下でもう一度する
        self.kaipoke.before_apply(session, plan, code, sha)
        with self._apply_lock:
            now = self.now()
            ap, prow = approvals.check(self.store, code=code, session=session, kind="apply", sha=sha, now=now)
            if not self.store.consume_approval(code, now):
                raise Refused("その承認番号はもう使われています（同じ番号で 2 回は反映できません）", 409)
            sid = session["id"]
            self.store.set_plan_status(prow["id"], "applying")
            self.bus.emit(sid, ev.status("applying"))
            try:
                if self.sql is None:
                    raise Refused("読み取りの係が用意されていないので、予定が変わっていないかを確かめられません", 503)
                check_basis(self.rk_cfg, plan, run_sql=lambda q: self.sql.run(q))
            except RkError as e:
                stale = BASIS_CHANGED in str(e)
                self.store.set_plan_status(prow["id"], "stale" if stale else "failed")
                self.bus.emit(sid, {**self._plan_event(session, self.store.get_plan_by_id(prow["id"]))})
                self.bus.emit(sid, ev.error("basis_changed" if stale else "basis_check", str(e), retry=True))
                raise Refused(str(e), 409) from None
            try:
                backup = self._ensure_backup(f"s{sid[:8]}-v{prow['version']}")
            except RkError as e:
                self.store.set_plan_status(prow["id"], "failed")
                raise Refused(f"バックアップを取れないので反映しません: {e}", 500) from None
            self.kaipoke.before_write(session, plan, prow)
            try:
                api = self.kaipoke.watching(self.api_factory(code, ap["user_id"]), sid, prow["id"])
                approved = f"画面の承認 {code}（user {ap['user_id']}・{ap['device']}・{now.isoformat()}）"
                res = apply_plan(self.rk_cfg, plan, api, approved, backup=backup["path"], now=self.now(),
                                 source={"relay_session": sid, "plan_version": prow["version"], "approval": code},
                                 progress=self._progress_cb(sid, "apply"))
            finally:
                self.kaipoke.wrote(session)
            self._store_run(session, res, kind="apply", approval=ap, plan_row=prow, started=now)
            self.store.set_plan_status(prow["id"], "applied" if res["ok"] else "failed")
            self.bus.emit(sid, self._run_event("apply", res))
            if res.get("human_check"):  # 承認番号を使った後に止まった（止まった 1 件は書いていない）。続きは新しい了承で
                res["human_check"] = self.kaipoke.open(session, res["human_check"], plan_id=prow["id"],
                                                       progress=[res["applied"], res["total"]])
            self.bus.emit(sid, ev.status("working"))
            return {k: v for k, v in res.items() if k != "run_dir"}

    def _undo_plan(self, run_id: str) -> dict:
        p = self.rk_cfg.runs_dir / run_id / "undo.json"
        if not p.exists():
            raise Refused("元に戻す案（undo.json）がありません", 404)
        return json.loads(p.read_text(encoding="utf-8"))

    def undo(self, session: dict, run_id: str, code: str, partial: bool = False) -> dict:
        run = self.store.get_run(run_id)
        if run is None or run["session_id"] != session["id"]:
            raise Refused("この相談の反映の記録ではありません", 404)
        with self._apply_lock:
            now = self.now()
            ap, _ = approvals.check(self.store, code=code, session=session, kind="undo",
                                    sha=plan_sha256(self._undo_plan(run_id)), now=now, target_run_id=run_id)
            if not self.store.consume_approval(code, now):
                raise Refused("その承認番号はもう使われています", 409)
            sid = session["id"]
            self.bus.emit(sid, ev.status("applying", "元に戻しています"))
            backup = self._ensure_backup(f"s{sid[:8]}-undo")
            api = self.api_factory(code, ap["user_id"])
            try:
                res = undo_run(self.rk_cfg, run_id, api, f"画面の承認 {code}（user {ap['user_id']}）",
                               backup=backup["path"], partial=partial, now=self.now(),
                               progress=self._progress_cb(sid, "undo"))
            except RkError as e:
                raise Refused(str(e), 409) from None
            self._store_run(session, res, kind="undo", approval=ap, plan_row=None, started=now)
            if res["ok"]:
                self.store.update_run(run_id, status="undone")
            self.bus.emit(sid, self._run_event("undo", res))
            self.bus.emit(sid, ev.status("working"))
            return {k: v for k, v in res.items() if k != "run_dir"}

    def run_plan(self, session: dict, run_id: str) -> dict:
        run = self.store.get_run(run_id)
        if run is None or run["session_id"] != session["id"]:
            raise Refused("この相談の反映の記録ではありません", 404)
        p = self.rk_cfg.runs_dir / run_id / "plan.json"
        return json.loads(p.read_text(encoding="utf-8"))

    def record_tool_call(self, session: dict, kind: str, target: str, status: int, ms: int,
                         sql_head: str | None = None, rows: int | None = None) -> None:
        try:
            self.store.add_tool_call(session["id"], kind=kind, target=target[:500], status=status, ms=ms,
                                     sql_head=(sql_head or "")[:300] or None, rows=rows)
        except Exception:
            pass  # 記録の失敗で読み取りを止めない
