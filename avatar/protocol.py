import re
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

MAX_TEXT = 3000
MAX_PORTRAIT = 5 * 1024 * 1024
MAX_VIDEO = 80 * 1024 * 1024
MAX_CHARACTERS = 40
MAX_NAME = 40
MIN_SPEED = 0.5
MAX_SPEED = 2.0
DEFAULT_SPEED = 1.0
LANGUAGES = ('Auto', 'Chinese', 'English', 'Japanese', 'Korean', 'German',
             'French', 'Russian', 'Portuguese', 'Spanish', 'Italian')
SPEAKERS = ('Vivian', 'Serena', 'Uncle_Fu', 'Dylan', 'Eric', 'Ryan', 'Aiden',
            'Ono_Anna', 'Sohee')

# Keep CJK ideographs, Latin letters, digits, whitespace, and common CN/EN punctuation.
_DISALLOWED_SCRIPT_CHARS = re.compile(
    r'[^\u4e00-\u9fff\u3400-\u4dbf'
    r'a-zA-Z0-9'
    r'\s'
    r'。，、；：？！…—～·「」『』（）【】《》〈〉'
    r'\u201c\u201d\u2018\u2019\u2026\u2014\u2013'
    r'.,;:!?\'\"\(\)\[\]{}\-_\/\\'
    r']+'
)


def filter_script_text(text: str) -> str:
    """Remove characters outside Chinese, English, digits, and punctuation."""
    return _DISALLOWED_SCRIPT_CHARS.sub('', text)


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)]
    speaker: str = 'Vivian'
    language: str = 'Auto'
    speed: float = Field(default=DEFAULT_SPEED, ge=MIN_SPEED, le=MAX_SPEED)

    @field_validator('text')
    @classmethod
    def only_script_chars(cls, value: str) -> str:
        filtered = filter_script_text(value).strip()
        if not filtered:
            raise ValueError('文稿仅支持中英文和标点符号')
        return filtered


class StartRequest(SpeechRequest):
    character_id: str | None = None


class CropRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    x: int
    y: int
    size: int


DesktopToken = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{48}$')]


class SessionOffer(BaseModel):
    model_config = ConfigDict(extra='forbid')

    type: Literal['offer']
    sdp: Annotated[str, StringConstraints(min_length=1, max_length=30_000)]
    character_id: str | None = None
    desktop_token: DesktopToken | None = None


class SpeakCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')

    type: Literal['speak']
    request: SpeechRequest
    continuous: bool = False


class AppendCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['append']
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)]

    @field_validator('text')
    @classmethod
    def only_script_chars(cls, value: str) -> str:
        return SpeechRequest.only_script_chars(value)


class OfferRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    type: Literal['offer']
    sdp: Annotated[str, StringConstraints(min_length=1, max_length=30_000)]
    request: StartRequest


def split_script(text: str, limit: int = 96) -> list[str]:
    remaining = text.strip()
    segments = []
    first_limit = 48

    def latest_break(window: str, marks: str, dotted: bool) -> int:
        for index in range(len(window) - 1, -1, -1):
            char = window[index]
            if char in marks:
                return index + 1
            if dotted and char == '.' and (index + 1 == len(remaining) or remaining[index + 1] in ' \n'):
                return index + 1
        return 0

    while remaining:
        cut = 0
        # Reduce first-WAV latency when the introduction has a natural break.
        if not segments and limit > first_limit and len(remaining) >= first_limit + 12:
            window = remaining[:first_limit]
            cut = latest_break(window, '。！？!?\n', True)
            if cut < first_limit // 2:
                cut = latest_break(window, '，；,;', False)
            if cut < first_limit // 2:
                cut = 0
        if not cut:
            if len(remaining) <= limit:
                segments.append(remaining)
                break
            window = remaining[:limit]
            cut = latest_break(window, '。！？!?\n', True)
            if cut < limit // 2:
                cut = latest_break(window, ' ，；,;', False)
            if cut < limit // 2:
                cut = limit
        piece = remaining[:cut].strip()
        remaining = remaining[cut:].lstrip()
        if piece:
            segments.append(piece)
    return segments
