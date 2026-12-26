"""つなぎ方: HTTP（urllib）・ssh のポート転送・コマンド実行（テストでは差し替える）。"""

from __future__ import annotations

import http.client
import json
import shlex
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from rk import RkError
from rk.config import Config
from rk.opsbase import ApiError

# runner(cmd, input_bytes, timeout) -> CompletedProcess（stdout/stderr は bytes）
Runner = Callable[[list, "bytes | None", float], subprocess.CompletedProcess]


def default_runner(cmd: list, input_bytes: bytes | None = None, timeout: float = 600) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout)
    except FileNotFoundError as e:
        raise RkError(f"コマンドが見つかりません: {cmd[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise RkError(f"時間切れ（{timeout:.0f} 秒）: {cmd[0]}") from e


def remote_cmd(cfg: Config, argv: list[str]) -> list[str]:
    """VPS で argv を動かすコマンド。pc は ssh 経由（引数はシェル用に引用）、vps はそのまま。web は断る。"""
    if cfg.mode == "web":
        raise RkError("この PC（RK_MODE=web）からはサーバーのコマンドを動かせません（SSH を使いません）")
    if cfg.mode == "vps":
        return list(argv)
    return ["ssh", "-o", "BatchMode=yes", cfg.ssh, " ".join(shlex.quote(a) for a in argv)]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SshTunnel:
    """ssh -N -L <空きポート>:127.0.0.1:<API ポート> を 1 回の実行のあいだだけ張る（Windows の OpenSSH は ControlMaster が無い）。"""

    def __init__(self, cfg: Config, popen: Callable = subprocess.Popen, wait_seconds: float = 20.0):
        self.cfg = cfg
        self.popen = popen
        self.wait_seconds = wait_seconds
        self.proc = None
        self.port: int | None = None

    def __enter__(self) -> int:
        if self.cfg.mode == "web":
            raise RkError("この PC（RK_MODE=web）からは SSH のポート転送を張りません")
        self.port = free_port()
        cmd = [
            "ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=30",
            "-L", f"{self.port}:127.0.0.1:{self.cfg.api_port}", self.cfg.ssh,
        ]
        try:
            self.proc = self.popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except FileNotFoundError as e:
            raise RkError("ssh が見つかりません（Windows の OpenSSH クライアントを入れてください）") from e
        deadline = time.monotonic() + self.wait_seconds
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                err = (self.proc.stderr.read() if self.proc.stderr else b"") or b""
                raise RkError("ssh のポート転送を始められません: " + err.decode("utf-8", "replace")[:400])
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return self.port
            except OSError:
                time.sleep(0.2)
        self.__exit__(None, None, None)
        raise RkError(f"ssh のポート転送が {self.wait_seconds:.0f} 秒で使えるようになりません")

    def __exit__(self, *exc) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except Exception:
                self.proc.kill()
        self.proc = None


def _origin(url: str) -> tuple[str, str, int | None]:
    u = urllib.parse.urlsplit(url)
    port = u.port or {"http": 80, "https": 443}.get(u.scheme.lower())
    return u.scheme.lower(), (u.hostname or "").lower(), port


class _RedirectGuard(urllib.request.HTTPRedirectHandler):
    """転送（30x）の守り。urllib は転送先へ Authorization を付けたまま行くので、
    別の入口（scheme・ホスト・ポートが違う）への転送はいつも断る。allow_same_origin が偽なら同じ入口へも行かない。"""

    def __init__(self, origin: tuple, allow_same_origin: bool):
        super().__init__()
        self.origin = origin
        self.allow_same_origin = allow_same_origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        dest = _origin(newurl)
        if not self.allow_same_origin or dest != self.origin:
            where = f"{dest[0]}://{dest[1]}" if dest[1] else "?"
            raise RkError(f"API の入口が別の場所への転送（HTTP {code} → {where}）を返したので、つながずに止めました。"
                          "ログインの情報を転送先へは送りません。入口（RK_BASE_URL）が正しいかを確かめてください")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Http:
    """base_url（…/api/v1）への JSON の HTTP。2xx 以外は ApiError。

    転送（30x）: 別の入口へはいつも行かない。follow_redirects=False（web）なら同じ入口への転送も行かずに止める。
    """

    def __init__(self, base_url: str, timeout: float = 120, headers: dict | None = None,
                 follow_redirects: bool = True):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.extra_headers = dict(headers or {})  # 例: 中継の User-Agent（監査ログに承認番号を残す）
        self._opener = urllib.request.build_opener(_RedirectGuard(_origin(self.base_url), follow_redirects))

    def request(self, method: str, path: str, body: Any = None, params: dict | None = None,
                token: str | None = None) -> Any:
        path = normalize_path(path)
        url = self.base_url + path
        if params:
            sep = "&" if "?" in url else "?"
            url += sep + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json", **self.extra_headers}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, method=method.upper(), data=data, headers=headers)
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8")
                return _parse(raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            raise ApiError(e.code, _parse(raw)) from None
        except urllib.error.URLError as e:
            raise RkError(f"API につながりません（{self.base_url}）: {e.reason}") from None


def _parse(raw: str) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw[:2000]


def normalize_path(path: str) -> str:
    """/api/v1 の後ろのパスだけを許す（別のホストや上の階層へは行かせない）。"""
    if path.startswith("/api/v1/"):
        path = path[len("/api/v1"):]
    if not path.startswith("/"):
        path = "/" + path
    if "://" in path or ".." in path.split("?")[0].split("/") or path.startswith("//"):
        raise RkError(f"パスが正しくありません: {path}")
    # 確認画面を通す・停止を解くのは人だけ（設計 kaipoke-human-check-design-2026-12-26 案 B）。どのつなぎ方でも断る
    if "human-check" in urllib.parse.unquote(path).lower():
        raise RkError("カイポケの確認画面は、管理者がらく助の画面で自分で通します（rk からは見ることも操作もできません）")
    return path


# ---------- relay モード（箱の中の rk → 中継の内側口） ----------
RELAY_TOKEN_HEADER = "X-RK-Relay-Token"
UPSTREAM_HEADER = "X-RK-Upstream"  # 中継が backend の応答をそのまま返したときの印（ApiError にする）


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:  # pragma: no cover - Linux の箱でだけ使う
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined]
        s.settimeout(self.timeout)
        s.connect(self._sock_path)
        self.sock = s


class RelayClient:
    """中継の内側口（/rk/...）への JSON の HTTP。合言葉（RK_RELAY_TOKEN）を毎回付ける。

    応答: 2xx → JSON。X-RK-Upstream の付いた 4xx/5xx → ApiError（backend の応答そのもの）。
    それ以外の 4xx/5xx → RkError（中継が断った理由 {"rk_error": "..."} を日本語で見せる）。
    """

    def __init__(self, url: str, token: str, timeout: float = 900, conn_factory: Callable | None = None):
        self.url = url
        self.token = token
        self.timeout = timeout
        self.conn_factory = conn_factory or self._default_conn

    def _default_conn(self):
        if self.url.startswith("unix:"):
            return _UnixHTTPConnection(self.url[len("unix:"):], self.timeout)
        u = urllib.parse.urlsplit(self.url)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        return cls(u.hostname, u.port, timeout=self.timeout)

    def request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        if params:
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json", RELAY_TOKEN_HEADER: self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn = self.conn_factory()
        try:
            conn.request(method.upper(), path, body=data, headers=headers)
            r = conn.getresponse()
            raw = r.read().decode("utf-8", "replace")
            status, upstream = r.status, r.getheader(UPSTREAM_HEADER)
        except OSError as e:
            raise RkError(f"中継につながりません（{self.url}）: {e}") from None
        finally:
            conn.close()
        parsed = _parse(raw)
        if 200 <= status < 300:
            return parsed
        if upstream:
            raise ApiError(status, parsed)
        if isinstance(parsed, dict) and isinstance(parsed.get("human_check"), dict):
            from rk.kaipoke_state import HumanCheckNeeded
            raise HumanCheckNeeded(parsed["human_check"])  # 中継が、カイポケの停止を見つけて止めた
        msg = parsed.get("rk_error") or parsed.get("detail") if isinstance(parsed, dict) else None
        raise RkError(str(msg or f"中継が断りました（HTTP {status}）"))


def relay_client(cfg: Config) -> RelayClient:
    if cfg.mode != "relay":
        raise RkError("この操作は RK_MODE=relay（中継の中）でだけ使えます")
    return RelayClient(cfg.relay_url, cfg.relay_token)
