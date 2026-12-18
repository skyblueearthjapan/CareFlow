"""API の窓口（rk.opsbase.Api の実装）と、つなぎ方（pc=ssh 転送・vps=直接・web=画面と同じ https の入口）の切り替え。

    from rk.session import open_api
    with open_api(cfg) as api:
        api.get("/auth/me")
"""

from __future__ import annotations

import contextlib
from typing import Any, Iterator

from rk.auth import TokenManager
from rk.config import Config
from rk.opsbase import ApiError
from rk import RkError
from rk.transport import Http, RelayClient, SshTunnel, normalize_path, relay_client


WEB_USER_AGENT = "rakusuke-rk/1.0"


class RkApi:
    def __init__(self, http: Http, tokens: TokenManager):
        self.http = http
        self.tokens = tokens

    def _do(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        try:
            return self.http.request(method, path, body, params, token=self.tokens.access_token())
        except ApiError as e:
            if e.status != 401:
                raise
            # 期限ずれなど → 1 回だけ取り直して再送（ログインの繰り返しにはならない: access_token が refresh を先に使う）
            self.tokens.invalidate_access()
            return self.http.request(method, path, body, params, token=self.tokens.access_token())

    def get(self, path: str, params: dict | None = None) -> Any:
        return self._do("GET", path, None, params)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        return self._do(method.upper(), path, body)


class RelayApi:
    """relay モードの窓口: 読む（GET・許可リストの POST）だけを中継の内側口へ。書き込みはここでは送らない。"""

    def __init__(self, client: RelayClient):
        self.client = client

    def get(self, path: str, params: dict | None = None) -> Any:
        return self.client.request("GET", "/rk/api/v1" + normalize_path(path), None, params)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method.upper() != "POST":
            raise RkError("反映は画面の承認を通してください（rk plan submit → 画面で承認 → rk apply --approved ap_…）")
        return self.client.request("POST", "/rk/api/v1" + normalize_path(path), body)


@contextlib.contextmanager
def open_api(cfg: Config, tunnel_factory=SshTunnel) -> Iterator[RkApi]:
    if cfg.mode == "relay":
        yield RelayApi(relay_client(cfg))  # type: ignore[misc]
        return
    if cfg.mode == "web":  # SSH は張らない。本人のアカウントで画面と同じ入口へ
        # 転送で Authorization を外へ出さない。名乗りは rk 自身（入口の Cloudflare は Python-urllib の名乗りを 1010 で断る）
        http = Http(cfg.base_url, follow_redirects=False, headers={"User-Agent": WEB_USER_AGENT})
        yield RkApi(http, TokenManager(cfg, http))
        return
    if cfg.mode == "vps":
        http = Http(cfg.api_base_remote)
        yield RkApi(http, TokenManager(cfg, http))
        return
    with tunnel_factory(cfg) as port:
        http = Http(f"http://127.0.0.1:{port}/api/v1")
        yield RkApi(http, TokenManager(cfg, http))
