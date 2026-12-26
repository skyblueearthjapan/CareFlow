"""確認を通してつなぐ (案 B) の API の形。正典は設計書 2026-12-26 の「取り決め」。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

AssistState = Literal["starting", "waiting_human", "passed", "failed", "expired", "cancelled"]

#: 写しの画素。写しの大きさに収まるかは RPA が見る。ここではおかしな値だけを断る。
_Pixel = Annotated[int, Field(ge=0, le=10_000)]


class AssistRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    assist_id: str = Field(alias="assistId")
    state: AssistState
    reason: str | None = None
    # 残り時間 (秒)。PC の時計がずれていても合うように、サーバーで引き算して渡す。
    remaining_sec: int | None = Field(default=None, alias="remainingSec")
    width: int | None = None
    height: int | None = None


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 押したときに見えていた写しの番号。画面が変わっていたら RPA が 409 で断る。
    frame_seq: int | None = Field(default=None, ge=0)


class ClickInput(_Input):
    type: Literal["click"]
    x: _Pixel
    y: _Pixel


class DragInput(_Input):
    type: Literal["drag"]
    points: list[tuple[_Pixel, _Pixel]] = Field(min_length=2, max_length=200)


class TextInput(_Input):
    type: Literal["text"]
    text: str = Field(min_length=1, max_length=100)


class KeyInput(_Input):
    type: Literal["key"]
    key: Literal[
        "Enter",
        "Tab",
        "Backspace",
        "Delete",
        "ArrowLeft",
        "ArrowRight",
        "ArrowUp",
        "ArrowDown",
    ]


AssistInput = Annotated[
    ClickInput | DragInput | TextInput | KeyInput,
    Field(discriminator="type"),
]
