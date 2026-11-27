"""Application settings loaded from environment via pydantic-settings."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration.

    All values can be overridden via environment variables (case-insensitive)
    or a `.env` file at backend root.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App ---
    app_env: str = Field(default="development")
    app_name: str = Field(default="CareLink Backend")
    log_level: str = Field(default="INFO")
    api_v1_prefix: str = Field(default="/api/v1")
    cors_origins: str = Field(default="http://localhost:3000")

    # --- Database ---
    database_url: str = Field(
        default="postgresql+asyncpg://carelink:carelink@localhost:5432/carelink"
    )
    database_echo: bool = Field(default=False)

    # --- JWT ---
    jwt_secret: str = Field(default="dev-only-secret-change-me-please-32chars")
    jwt_algorithm: str = Field(default="HS256")
    jwt_access_ttl_seconds: int = Field(default=3600)
    jwt_refresh_ttl_seconds: int = Field(default=60 * 60 * 24 * 30)

    # --- External APIs ---
    google_maps_api_key: str = Field(default="")

    # --- Integrations forward target ---
    integration_base_url: str = Field(default="http://integrations:8001")

    # --- Kaipoke API (Wave 4-A) ---
    kaipoke_api_base_url: str = Field(default="https://kaipoke-api.net")
    kaipoke_api_token: str = Field(default="")
    # カイポケ ログイン情報の暗号化鍵 (C-1)。未設定時は jwt_secret から導出する
    # (services/kaipoke/credentials.py)。鍵を変えると保存済みパスワードは復号
    # 不能になり UI で再設定が必要。
    kaipoke_cred_secret: str | None = Field(default=None)
    kaipoke_export_dir: str = Field(default="/tmp/carelink/exports")
    kaipoke_export_ttl_seconds: int = Field(default=1800)  # 30 minutes
    # Live noVNC monitor URL. NOTE: this is the *websockify* host (port 6080),
    # NOT the Flask host — kaipoke-api's own /api/kaipoke/vnc-url returns a
    # kaipoke-api.net/novnc/... URL that hits Flask (port 5000) and does not
    # serve noVNC. Both hosts sit behind Cloudflare Access (manager OTP).
    kaipoke_novnc_url: str = Field(default="https://novnc.kaipoke-api.net/vnc.html")
    # RPA (auto_apply) がサービス内容の分岐に対応しているか
    # (docs/plans/kaipoke-service-content-design.md §3 / Phase S3)。
    #
    # False (既定) = RPA は「精神基本療養費Ⅰ・正看」しか登録できない。この間、
    # 准看 / 一般の add は **送信対象から除外**する (送ると RPA が既定の
    # 精神科・看護師等で登録してしまい、カイポケ側が黙って間違った値になる)。
    # S3 (option 文言の採取 → 分岐実装 → 実機 1 件テスト) が終わったら True。
    kaipoke_rpa_service_branch_enabled: bool = Field(default=False)

    # --- 訪問の音声記録 (docs/plans/visit-voice-record-design-2026-09-17.md §10-1) ---
    # 音声バイナリは DB ではなくファイルシステム (bind-mount) に置く。写真
    # (VISIT_PHOTOS_DIR) と同じ作法で、本番はホスト側を `chown 999:999` すること。
    # レイアウトは ``{VISIT_AUDIO_DIR}/{yyyy}/{mm}/{recording_id}.{ext}``。
    visit_audio_dir: str = Field(default="/opt/carelink/data/visit_audio")
    # 受領上限 (超過は 413)。既定 20 MiB = Vertex の inlineData 上限
    # (``vertex_client.MAX_INLINE_AUDIO_BYTES``) と同じ値に揃える。ここを超える
    # 音声は受け取れても AI に送れず ``too_large`` で failed になるだけなので、
    # 受領の時点で 413 にして端末に伝える。32kbps 換算で約 87 分。
    visit_audio_max_bytes: int = Field(default=20_971_520)
    # 音声の保持日数 (文字起こし・要約は訪問と同じ寿命で残す)。
    # 下限 30 日は purge 側でガードする (誤設定で証跡を焼かないため)。
    visit_audio_retention_days: int = Field(default=90)

    # --- サインで記録 (docs/plans/signature-checkin-design-2026-10-06.md §5-1) ---
    # 退出のときにもらったサインの画像。音声と同じく bind-mount のディレクトリに置く
    # (本番はホスト側を `chown 999:999`)。レイアウトは
    # ``{VISIT_SIGNATURES_DIR}/{yyyy}/{mm}/{signature_id}.png`` (年月は受け取った日・JST)。
    # 証拠なので **日ごとのバックアップに含める** (backup-carelink-db.sh)。
    visit_signatures_dir: str = Field(default="/opt/carelink/data/visit_signatures")
    # 受け取る上限 (超過は 413)。1 枚は数十 KB。PNG / JPEG だけ受け付ける。
    visit_signature_max_bytes: int = Field(default=2_097_152)
    # 画像の保持日数 (既定 5 年)。過ぎたら画像だけ消し、記録の行は残す。
    visit_signature_retention_days: int = Field(default=1825)

    # AI プロバイダ。``none`` = 受領のみ (文字起こし・要約を行わない)。
    # **コード既定は ``none``**: 環境変数を置き忘れた環境 (ローカル・CI・新しい
    # VPS) が黙って Vertex へ患者の音声を送るより、受領だけして止まる方が安全。
    # 本番は ``docs/deployment/env-template.md`` が ``vertex`` を明示する。
    voice_ai_provider: str = Field(default="none")
    vertex_project_id: str = Field(default="rakusuke-voice")
    # 東京固定 (global は使わない = 国内処理の前提。設計 §1-i)。
    vertex_location: str = Field(default="asia-northeast1")
    vertex_model_transcribe: str = Field(default="gemini-2.5-flash")
    # 予約 (現在未使用)。文字起こしと要約は 1 コールで行うため、実際に使うのは
    # ``vertex_model_transcribe`` だけ。要約を別モデルへ分ける日まで据え置き。
    vertex_model_summary: str = Field(default="gemini-2.5-flash")
    # SA キー (bind-mount・0400)。google-auth が読む標準の環境変数名と同じ。
    google_application_credentials: str = Field(
        default="/opt/carelink/secrets/rakusuke-voice-sa.json"
    )
    # AI 1 コールのタイムアウト (秒)。
    voice_ai_timeout_seconds: int = Field(default=240)
    # ``transcribing`` のまま放置された録音を failed 化するまでの分数。
    # 専用のジョブテーブルは作らず status + updated_at で判定する (設計 §2-4)。
    # 1 コールのタイムアウト (240 秒) + jobs 側の再試行 (429 の 5 秒待ち込みで
    # 最悪もう 1 回) より確実に長く取る。短いと **走っているジョブ** を
    # failed に倒してしまう。
    voice_job_stale_minutes: int = Field(default=20)

    # --- カルテの下書きを決めた管理者のサインインした AI の席で (docs/plans/karte-via-seat-2026-10-13.md) ---
    # 拠点の旗 ``karte_via_seat`` が ON の拠点だけ使う。失敗したら Gemini の要約に戻る。
    # 中継 (carelink-agent) のサーバーどうしの口。ホストへは出ていない (backend の網の中だけ)。
    agent_relay_service_url: str = Field(default="http://carelink-agent:8092")
    # 合言葉 (秘密)。中継の /opt/carelink/secrets/agent-relay.env の AGENT_RELAY_SERVICE_TOKEN と同じ値。
    # 空なら呼ばない (seat_config で Gemini のまま)。
    agent_relay_service_token: str = Field(default="")
    # 中継へ 1 回頼むときの打ち切り (秒)。中継の中の打ち切り (AGENT_KARTE_TIMEOUT=90) より少し長く。
    karte_seat_timeout_seconds: int = Field(default=100)

    # --- Google ドライブ (勤務表のスプレッドシート・docs/plans/leave-and-kinmu-sheet-design-2026-10-20.md §7-3) ---
    # 手順は docs/deployment/google-drive-setup.md。クライアント ID・秘密・リダイレクト URI の
    # どれかが空なら「未設定」として動き、画面に準備の案内を出す (接続の口は 409)。
    google_drive_client_id: str = Field(default="")
    google_drive_client_secret: str = Field(default="")
    # 例 https://carelink.kaipoke-api.net/api/v1/google-drive/callback (Cloud の OAuth クライアントに登録した値と一字一句同じ)。
    google_drive_redirect_uri: str = Field(default="")
    # Google Picker (保存先フォルダを選ぶ) の API キーとアプリ ID (Cloud のプロジェクト番号)。
    google_picker_api_key: str = Field(default="")
    google_picker_app_id: str = Field(default="")
    # リフレッシュトークンを Fernet で暗号化する鍵の元。未設定なら jwt_secret から導出する
    # (kaipoke_cred_secret と同じ作法)。変えると保存済みのトークンは読めなくなり、接続し直しになる。
    google_drive_token_secret: str | None = Field(default=None)

    # --- 予定のお知らせ (SMS・docs/plans/sms-notify-design-2026-11-16.md §7・§8) ---
    # mock = 記録するだけ (既定) / kddi = KDDI Message Cast へ送る。
    sms_provider: str = Field(default="mock")
    # KDDI の接続の値 (秘密)。本番 VPS の秘密のファイルにだけ置く。コード・文書・試験に書かない。
    # host はホスト名だけ (https:// は付けなくてよい)。
    sms_kddi_host: str = Field(default="")
    sms_kddi_agg_id: str = Field(default="")
    sms_kddi_bot_id: str = Field(default="")
    # 相手の携帯に出る送信元の番号 (+81 を付けない)。
    sms_kddi_sms_number: str = Field(default="")
    sms_kddi_basic_id: str = Field(default="")
    sms_kddi_basic_password: str = Field(default="")
    # 送り方: test (既定) = sms_test_allowlist にある番号にだけ実際に送る (一覧が空なら 1 件も
    # 送らない・skipped / skip_reason=test_mode)。live = 全員に送る (一覧は見ない)。
    # test / live 以外の値は test として扱う (誤って全員へ送らないため)。
    sms_send_mode: str = Field(default="test")
    # 試験の守り: 番号 (数字だけ・カンマ区切り)。test のあいだは、ここにある番号にだけ送る。
    sms_test_allowlist: str = Field(default="")
    # 変更のお知らせの頭の【 】に入れる短い名前 (空なら business_profile.station_name)。
    sms_station_short_name: str = Field(default="")
    # 送ってよい時間帯 (日本時間・"HH:MM-HH:MM"・終わりの時刻は含まない)。
    sms_send_hours: str = Field(default="08:00-20:00")
    # 「来週のお知らせがまだ送られていません」のベルを出す曜日と時刻 (日本時間・"fri 15:00")。
    # 空なら出さない。変更の検知の cron (5 分おき) の中で見る (golive 設計 §3-2 E)。
    sms_week_reminder: str = Field(default="fri 15:00")

    @field_validator("cors_origins")
    @classmethod
    def _normalize_origins(cls, value: str) -> str:
        # Allow comma-separated string; we expose helper below.
        return value.strip()

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret(cls, value: str, info: ValidationInfo) -> str:
        """Reject short JWT secrets in production.

        In dev/test we keep the lax default to avoid friction; production must
        provide >=32 char secrets to keep HS256 signatures meaningful.
        """
        app_env = (info.data.get("app_env") or "").lower()
        if app_env in {"prod", "production"} and len(value) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters in production")
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        """Parsed list of CORS origins (commas, whitespace tolerant)."""
        if not self.cors_origins:
            return []
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"prod", "production"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor (call this everywhere instead of constructing Settings)."""
    return Settings()
