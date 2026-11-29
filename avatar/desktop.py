import asyncio
import re
from contextlib import suppress
from io import BytesIO
from typing import Literal
from urllib.parse import urlsplit

import numpy as np
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from PIL import Image
from pydantic import BaseModel

from .protocol import DesktopToken

router = APIRouter()
_BEARER = re.compile(r'Bearer ([a-f0-9]{48})')


class DesktopFeed:
    def __init__(self):
        self.owner = None
        self.expiry = None
        self.queue = None
        self.last = None

    def offer(self, owner, image: np.ndarray) -> None:
        if self.owner is owner and self.queue is not None and self.last is not image:
            self.last = image
            self.put_latest(image)

    def put_latest(self, value) -> None:
        if self.queue is not None:
            if self.queue.full():
                self.queue.get_nowait()
            self.queue.put_nowait(value)

    def subscribe(self) -> asyncio.Queue:
        self.last = None
        self.queue = asyncio.Queue(maxsize=1)
        return self.queue

    def disconnect(self) -> None:
        self.put_latest(None)
        self.queue = None
        self.last = None


class DesktopStreams:
    def __init__(self):
        self.feeds: dict[str, DesktopFeed] = {}

    def bind(self, token: str, owner) -> DesktopFeed:
        feed = self.feeds.setdefault(token, DesktopFeed())
        if feed.expiry is not None:
            feed.expiry.cancel()
            feed.expiry = None
        feed.owner = owner
        return feed

    def unbind(self, token: str, owner) -> None:
        feed = self.feeds.get(token)
        if feed is not None and feed.owner is owner:
            feed.owner = None
            # Changing the selected character starts a fresh preview in the same tab.
            feed.expiry = asyncio.get_running_loop().call_later(6, self.expire, token, feed)

    def expire(self, token: str, feed: DesktopFeed) -> None:
        feed.disconnect()
        self.feeds.pop(token, None)


streams = DesktopStreams()


class DesktopControl(BaseModel):
    token: DesktopToken
    action: Literal['status', 'close'] = 'status'


@router.post('/api/desktop')
async def desktop_control(command: DesktopControl, request: Request):
    origin = request.headers.get('origin')
    if origin and urlsplit(origin).netloc.lower() != request.headers.get('host', '').lower():
        raise HTTPException(403, '来源无效')
    feed = streams.feeds.get(command.token)
    if feed is not None and command.action == 'close':
        feed.disconnect()
    return {'connected': feed is not None and feed.queue is not None}


def encode_frame(image: np.ndarray) -> bytes:
    frame = Image.fromarray(image)
    frame.thumbnail((544, 544), Image.Resampling.BILINEAR)
    with BytesIO() as data:
        frame.save(data, 'JPEG', quality=88, subsampling=0)
        return data.getvalue()


async def send_frames(socket: WebSocket, queue: asyncio.Queue):
    while (frame := await queue.get()) is not None:
        jpeg = await asyncio.to_thread(encode_frame, frame)
        await socket.send_bytes(jpeg)


@router.websocket('/ws/desktop')
async def desktop_socket(socket: WebSocket):
    credential = _BEARER.fullmatch(socket.headers.get('authorization', ''))
    if not credential or socket.headers.get('origin'):
        await socket.close(code=1008)
        return
    token = credential[1]
    feed = streams.feeds.get(token)
    await socket.accept()
    if feed is None or feed.queue is not None or streams.feeds.get(token) is not feed:
        await socket.close(code=4404 if feed is None else 4409)
        return

    queue = feed.subscribe()
    sending = asyncio.create_task(send_frames(socket, queue))
    receiving = asyncio.create_task(socket.receive())
    try:
        done, _ = await asyncio.wait((sending, receiving), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
    finally:
        if feed.queue is queue:
            feed.disconnect()
        for task in (sending, receiving):
            task.cancel()
        await asyncio.gather(sending, receiving, return_exceptions=True)
        with suppress(RuntimeError, WebSocketDisconnect, OSError):
            await socket.close()
