import asyncio
import logging
import math
import os
import random
import re
from collections import deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from fractions import Fraction
from urllib.parse import urlsplit

import numpy as np
from aioice.ice import Connection as IceConnection
from aiortc import MediaStreamTrack, RTCBundlePolicy, RTCConfiguration, RTCPeerConnection
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame, VideoFrame

from .engine import SetupError, VideoSpec

logger = logging.getLogger('uvicorn.error').getChild(__name__)
_gather_candidates = IceConnection.gather_candidates


def udp_port_range() -> range:
    start = int(os.environ.get('AVATAR_RTC_UDP_PORT_MIN', '50000'))
    end = int(os.environ.get('AVATAR_RTC_UDP_PORT_MAX', '51000'))
    if not (0 < start <= end <= 65535):
        raise SetupError('AVATAR_RTC_UDP_PORT_MIN/MAX 必须是 1 到 65535 之间的端口范围。')
    return range(start, end + 1)


@asynccontextmanager
async def _bind_ice_in_range():
    loop = asyncio.get_running_loop()
    original = loop.create_datagram_endpoint
    ports = list(udp_port_range())

    async def create_datagram_endpoint(protocol_factory, *args, local_addr=None, **kwargs):
        if not local_addr or local_addr[1] != 0:
            return await original(protocol_factory, *args, local_addr=local_addr, **kwargs)
        host, _port, *rest = local_addr
        order = ports[:]
        random.shuffle(order)
        errors = []
        for port in order:
            try:
                result = await original(protocol_factory, *args, local_addr=(host, port, *rest), **kwargs)
            except OSError as exc:
                errors.append(exc)
                continue
            logger.info('WebRTC bound UDP %s:%s', host, port)
            return result
        raise SetupError(f'无法在 UDP {ports[0]}-{ports[-1]} 绑定媒体端口。') from (errors[-1] if errors else None)

    loop.create_datagram_endpoint = create_datagram_endpoint
    try:
        yield
    finally:
        loop.create_datagram_endpoint = original


async def _gather_candidates_in_range(self):
    async with _bind_ice_in_range():
        return await _gather_candidates(self)


IceConnection.gather_candidates = _gather_candidates_in_range


_PRIVATE_IP = re.compile(
    r'^(?:10\.|127\.|169\.254\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)'
)
_IPV4 = re.compile(r'\d{1,3}(?:\.\d{1,3}){3}')


def advertised_ip(host_header: str | None = None) -> str | None:
    if pinned := os.environ.get('AVATAR_RTC_PUBLIC_IP', '').strip():
        return pinned
    host = urlsplit(f'//{host_header or ""}').hostname or ''
    if _IPV4.fullmatch(host) and not _PRIVATE_IP.match(host):
        return host
    return None


def advertise_sdp(sdp: str, host_header: str | None = None) -> str:
    ip = advertised_ip(host_header)
    if not ip:
        return sdp

    def replace_ip(match: re.Match) -> str:
        current = match.group(0)
        return ip if _PRIVATE_IP.match(current) else current

    return _IPV4.sub(replace_ip, sdp)


def create_peer() -> RTCPeerConnection:
    return RTCPeerConnection(RTCConfiguration(iceServers=[], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))


@dataclass
class MediaChunk:
    start: int
    audio: np.ndarray
    video: np.ndarray
    end: int
    live: bool = True


class RtcMedia:
    """Give the two RTP tracks a common sample clock and a bounded render queue."""

    def __init__(self):
        self.chunks: deque[MediaChunk] = deque()
        self.pending: list[tuple[np.ndarray, np.ndarray, bool]] = []
        self.pending_samples = 0
        self.buffering = True
        self.ready = asyncio.Event()
        self.changed = asyncio.Event()
        self.stopped = asyncio.Event()
        self.updates: asyncio.Queue = asyncio.Queue(maxsize=1)
        self.cursor = {'audio': 0, 'video': 0}
        self.origin = None
        self.end = 0
        self.samples = 0
        self.live_samples = 0
        self.spoken = 0
        self.finished = False
        self.last_image = None
        self.on_video = None
        self.last_update = None
        self.idle_frames = None
        self.idle_next = 0
        self._idle_fill = False
        self._idle_task = None
        self.speech_stop = asyncio.Event()
        self.live_hold: deque[tuple[np.ndarray, np.ndarray]] = deque()
        self._holding = False

    def configure(self, spec: VideoSpec):
        if spec.sample_rate % 50 or spec.sample_rate % spec.fps:
            raise SetupError('采样率必须支持 20 毫秒音频包，并能被视频帧率整除。')
        self.rate = spec.sample_rate
        self.fps = spec.fps
        self.chunk_frames = spec.frames_per_chunk
        self.time_base = Fraction(1, self.rate)
        self.step = {'audio': self.rate // 50, 'video': self.rate // spec.fps}
        self.alignment = math.lcm(*self.step.values())
        self.max_chunks = max(3, math.ceil(self.rate / spec.chunk_samples) + 1)
        self.max_hold = max(self.max_chunks, 20)

    def use_idle(self, frames: np.ndarray):
        frames = np.asarray(frames)
        if frames.ndim == 3:
            frames = frames[None]
        if frames.ndim != 4 or len(frames) < 1 or frames.dtype != np.uint8:
            raise SetupError('静态视频帧无效。')
        self.idle_frames = frames
        self.idle_next = 0

    def idle_remaining(self) -> int:
        if self.idle_frames is None or not len(self.idle_frames):
            return 0
        position = self.idle_next % len(self.idle_frames)
        return 0 if position == 0 else len(self.idle_frames) - position

    def put_idle(self, count: int):
        if self.idle_frames is None or count < 1:
            return
        total = len(self.idle_frames)
        index = (self.idle_next + np.arange(count)) % total
        video = np.ascontiguousarray(self.idle_frames[index])
        pcm = np.zeros(count * (self.rate // self.fps), dtype=np.int16)
        self.idle_next = (self.idle_next + count) % total
        self.put(pcm, video, live=False)

    def close_idle_cycle(self):
        while left := self.idle_remaining():
            self.put_idle(min(left, self.chunk_frames))

    def start_idle(self):
        self.finished = False
        self._idle_fill = True
        if self._idle_task is not None and not self._idle_task.done():
            return self._idle_task
        self._idle_task = asyncio.create_task(self.fill_idle())
        return self._idle_task

    def resume_idle(self):
        if self.stopped.is_set() or self.idle_frames is None:
            return
        self.start_idle()

    def cancel_speech(self):
        self.speech_stop.set()
        self.changed.set()

    def begin_hold(self):
        self._holding = True

    def flush_hold(self):
        while self.live_hold:
            pcm, video = self.live_hold.popleft()
            self.schedule(pcm, video, True)
        self._holding = False
        self.changed.set()

    async def fill_idle(self):
        total = 0 if self.idle_frames is None else len(self.idle_frames)
        while self._idle_fill and not self.stopped.is_set() and total:
            if not await self.wait_for_space():
                return
            if not self._idle_fill or self.stopped.is_set():
                return
            left = self.idle_remaining()
            self.put_idle(min(self.chunk_frames, left if left else total))

    async def splice_to_live(self):
        self.begin_hold()
        self._idle_fill = False
        self.changed.set()
        task = self._idle_task
        self._idle_task = None
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task
        while self.idle_remaining() and not self.stopped.is_set():
            if not await self.wait_for_space():
                self.flush_hold()
                return
            self.put_idle(min(self.idle_remaining(), self.chunk_frames))
        while self.live_hold and not self.stopped.is_set() and not self.speech_stop.is_set():
            if not await self.wait_for_space(live=True):
                break
            pcm, video = self.live_hold.popleft()
            self.schedule(pcm, video, True)
            self.changed.set()
        self.flush_hold()

    def stop(self):
        self._idle_fill = False
        self.stopped.set()
        self.ready.set()
        self.changed.set()

    async def wait_for_space(self, live: bool = False) -> bool:
        def halted():
            return self.stopped.is_set() or (live and self.speech_stop.is_set())

        while len(self.chunks) + len(self.pending) >= self.max_chunks and not halted():
            self.changed.clear()
            await self.wait_for_playback()
        return not halted()

    async def wait_for_generate_space(self) -> bool:
        def halted():
            return self.stopped.is_set() or self.speech_stop.is_set()

        while not halted():
            if self._holding:
                if len(self.live_hold) < self.max_hold:
                    return True
            elif len(self.chunks) + len(self.pending) < self.max_chunks:
                return True
            self.changed.clear()
            await self.wait_for_playback()
        return False

    async def wait_played(self, until: int):
        while min(self.cursor.values()) < until and not self.stopped.is_set() and not self.speech_stop.is_set():
            self.changed.clear()
            await self.wait_for_playback()

    def put(self, audio: np.ndarray, video: np.ndarray, live: bool = True):
        pcm = audio if audio.dtype == np.int16 else (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        if live:
            self.live_samples += len(pcm)
        self.samples += len(pcm)
        if live and self._holding:
            self.live_hold.append((pcm, np.ascontiguousarray(video)))
            return
        if self.buffering and live:
            self.pending.append((pcm, video, live))
            self.pending_samples += len(pcm)
            if self.pending_samples >= self.rate:
                self.release_buffer()
            return
        if self.buffering:
            self.release_buffer()
        self.schedule(pcm, video, live)

    def schedule(self, pcm: np.ndarray, video: np.ndarray, live: bool = True):
        # Resume at a timestamp both tracks can reach without replaying packets.
        start = max(self.end, *self.cursor.values())
        start = (start + self.alignment - 1) // self.alignment * self.alignment
        length = (len(pcm) + self.alignment - 1) // self.alignment * self.alignment
        self.end = start + length
        self.chunks.append(MediaChunk(start, pcm, video, self.end, live))

    def release_buffer(self):
        for pcm, video, live in self.pending:
            self.schedule(pcm, video, live)
        self.pending.clear()
        self.pending_samples = 0
        self.buffering = False
        if self.origin is None:
            try:
                self.origin = asyncio.get_running_loop().time()
            except RuntimeError:
                self.origin = 0
            self.ready.set()

    async def drain(self):
        self.finished = True
        self.release_buffer()
        while min(self.cursor.values()) < self.end and not self.stopped.is_set():
            self.changed.clear()
            await self.wait_for_playback()
        if not self.stopped.is_set():
            # Keep both tracks alive while the receiver plays its last buffered media.
            try:
                await asyncio.wait_for(self.stopped.wait(), timeout=.8)
            except asyncio.TimeoutError:
                pass

    async def wait_for_playback(self):
        try:
            await asyncio.wait_for(self.changed.wait(), 15)
        except asyncio.TimeoutError as exc:
            raise SetupError('WebRTC 媒体发送超时，请重新开始。') from exc

    def report(self, stage: str):
        progress = stage, self.spoken // self.rate
        if progress == self.last_update:
            return
        self.last_update = progress
        if self.updates.full():
            self.updates.get_nowait()
        self.updates.put_nowait({'type': 'playback', 'stage': stage, 'seconds': progress[1]})

    async def frame(self, kind: str):
        await self.ready.wait()
        if self.stopped.is_set():
            raise MediaStreamError
        index = self.cursor[kind]
        count = self.step[kind]
        delay = self.origin + index / self.rate - asyncio.get_running_loop().time()
        if delay > 0:
            try:
                await asyncio.wait_for(self.stopped.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
        if self.stopped.is_set():
            raise MediaStreamError

        chunk = next((item for item in self.chunks if item.start <= index < item.end), None)
        if chunk is None and index >= self.end and not self.finished and not self.buffering:
            self.buffering = True
            logger.info('WebRTC buffer underrun after %.2fs of speech', self.spoken / self.rate)
        if kind == 'audio':
            samples = np.zeros((1, count), dtype=np.int16)
            if chunk is not None:
                offset = index - chunk.start
                content = chunk.audio[offset:offset + count]
                samples[0, :len(content)] = content
                if chunk.live:
                    self.spoken += len(content)
                    self.report('playing')
            elif not self.finished or index < self.end:
                self.report('buffering')
            output = AudioFrame.from_ndarray(samples, format='s16', layout='mono')
            output.sample_rate = self.rate
        else:
            if chunk is not None:
                index_in_chunk = (index - chunk.start) // count
                self.last_image = np.ascontiguousarray(chunk.video[min(index_in_chunk, len(chunk.video) - 1)])
            if self.last_image is None:
                raise MediaStreamError
            if self.on_video is not None:
                self.on_video(self.last_image)
            output = VideoFrame.from_ndarray(self.last_image, format='rgb24')

        self.cursor[kind] += count
        while self.chunks and self.chunks[0].end <= min(self.cursor.values()):
            self.chunks.popleft()
            self.changed.set()
        output.pts = index
        output.time_base = self.time_base
        return output


class AvatarTrack(MediaStreamTrack):
    def __init__(self, media: RtcMedia, kind: str):
        super().__init__()
        self.media = media
        self.kind = kind

    async def recv(self):
        if self.readyState != 'live':
            raise MediaStreamError
        return await self.media.frame(self.kind)
