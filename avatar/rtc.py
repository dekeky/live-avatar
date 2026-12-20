import asyncio
import logging
import math
import os
import random
import re
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from fractions import Fraction
from urllib.parse import urlsplit

import numpy as np
from aioice.ice import Connection as IceConnection
from aiortc import MediaStreamTrack, RTCBundlePolicy, RTCConfiguration, RTCPeerConnection
from aiortc.codecs import h264, vpx
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame, VideoFrame

from .composite import LoopFrames
from .engine import SetupError, VideoSpec

logger = logging.getLogger('uvicorn.error').getChild(__name__)
_gather_candidates = IceConnection.gather_candidates

# aiortc defaults to ~1 Mbps (cap 3 Mbps), which softens 1080x1440 preview.
_VIDEO_BITRATE = int(os.environ.get('AVATAR_RTC_VIDEO_BITRATE', '3000000'))
_VIDEO_BITRATE_MIN = int(os.environ.get('AVATAR_RTC_VIDEO_BITRATE_MIN', '500000'))
_VIDEO_BITRATE_MAX = int(os.environ.get('AVATAR_RTC_VIDEO_BITRATE_MAX', '8000000'))
if not 0 < _VIDEO_BITRATE_MIN <= _VIDEO_BITRATE <= _VIDEO_BITRATE_MAX:
    raise SetupError('视频码率应满足 0 < 最低码率 ≤ 初始码率 ≤ 最高码率。')
for _codec in (h264, vpx):
    _codec.DEFAULT_BITRATE = _VIDEO_BITRATE
    _codec.MIN_BITRATE = _VIDEO_BITRATE_MIN
    _codec.MAX_BITRATE = _VIDEO_BITRATE_MAX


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
    video: np.ndarray | LoopFrames
    end: int
    live: bool = True


class RtcMedia:
    """Give the two RTP tracks a common sample clock and a bounded render queue."""

    def __init__(self):
        self.chunks: deque[MediaChunk] = deque()
        self.pending: list[tuple[np.ndarray, np.ndarray | LoopFrames, bool]] = []
        self.pending_samples = 0
        self.buffering = True
        self.ready = asyncio.Event()
        self.changed = asyncio.Event()
        self.stopped = asyncio.Event()
        self.updates: asyncio.Queue = asyncio.Queue(maxsize=1)
        self.cursor = {'audio': 0, 'video': 0}
        self.origin = None
        self.paced = False
        self.video_until = 0
        self.audio_lookahead = 0
        self.video_ready = asyncio.Event()
        self.video_reset = asyncio.Event()
        self.cancel_epoch = 0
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
        self.live_hold: deque[tuple[np.ndarray, np.ndarray | LoopFrames]] = deque()
        self._holding = False
        self.underruns = self.skipped_video = 0
        self.last_frame_at = {}
        self.peak_gap_ms = dict(audio=0, video=0)

    def configure(self, spec: VideoSpec):
        if spec.sample_rate % 50 or spec.sample_rate % spec.fps:
            raise SetupError('采样率必须支持 20 毫秒音频包，并能被视频帧率整除。')
        self.rate = spec.sample_rate
        self.fps = spec.fps
        self.chunk_frames = spec.frames_per_chunk
        self.time_base = Fraction(1, self.rate)
        self.step = {'audio': self.rate // 50, 'video': self.rate // spec.fps}
        self.alignment = math.lcm(*self.step.values())
        self.chunk_samples = spec.chunk_samples
        self.start_samples = max(1, int(os.getenv('AVATAR_PREBUFFER_MS', '1920'))) * self.rate // 1000
        self.max_samples = max(self.start_samples + self.chunk_samples, 2 * self.chunk_samples,
                               int(os.getenv('AVATAR_QUEUE_MS', '3840')) * self.rate // 1000)
        self.max_chunks = math.ceil(self.max_samples / self.chunk_samples)
        self.max_video_bytes = max(1, int(os.getenv('AVATAR_QUEUE_MIB', '128'))) * 1024**2
        self.recover_samples = self.chunk_samples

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
        if self.idle_next + count <= total:
            video = self.idle_frames[self.idle_next:self.idle_next + count]
        else:
            video = LoopFrames(self.idle_frames, self.idle_next, count)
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

    def start_speech(self):
        self.speech_stop.clear()
        self.live_samples = self.spoken = self.underruns = 0
        self.last_update = None
        self.recover_samples = self.chunk_samples
        self.last_frame_at = {}
        self.peak_gap_ms = dict(audio=0, video=0)
        self.skipped_video = 0
        self.begin_hold()

    def cancel_speech(self):
        self.speech_stop.set()
        self.cancel_epoch += 1
        self.live_hold.clear()
        self.pending.clear()
        self.pending_samples = 0
        self._holding = False
        self.buffering = self.origin is None
        self.chunks.clear()
        if self.paced:
            # Reuse only unsent timestamps for idle, never media already on the wire.
            self.cursor['video'] = self.video_until
            self.video_reset.set()
            if self.idle_frames is not None:
                self.last_image = self.idle_frames[0]
        self.end = max(self.cursor.values())
        self.idle_next = 0
        if self.updates.full():
            self.updates.get_nowait()
        self.changed.set()
        self.resume_idle()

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
            # Slices share the mmap. Keep preview lookahead short even for long idle loops.
            self.put_idle(min(max(1, self.fps // 5), left or total))

    async def splice_to_live(self):
        if not self._holding and not self._idle_fill and not self.idle_remaining():
            return
        self._idle_fill = False
        task, self._idle_task = self._idle_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.stopped.is_set() or self.speech_stop.is_set():
            return
        # Finish a nearby natural seam, never force a multi-second idle cycle.
        if self.idle_remaining() <= self.fps // 5:
            self.close_idle_cycle()
        self.idle_next = 0
        self.release_buffer()
        self.flush_hold()

    def queued_samples(self):
        remaining = sum(max(0, c.end - max(c.start, self.cursor['audio']))
                        for c in self.chunks if c.live)
        return remaining + self.pending_samples + sum(len(pcm) for pcm, _ in self.live_hold)

    def video_bytes(self):
        return (sum(c.video.nbytes for c in self.chunks if c.live)
                + sum(v.nbytes for _, v, _ in self.pending)
                + sum(v.nbytes for _, v in self.live_hold))

    async def enqueue(self, samples, frames):
        if not await self.wait_for_generate_space(len(samples), frames.nbytes):
            return False
        self.put(samples, frames)
        if self._holding and (self.queued_samples() >= self.start_samples
                              or self.video_bytes() >= self.max_video_bytes):
            await self.splice_to_live()
        return not self.speech_stop.is_set() and not self.stopped.is_set()

    async def flush_speech(self):
        if self._holding:
            await self.splice_to_live()
        if self.pending:
            self.release_buffer()

    def stop(self):
        self._idle_fill = False
        self.stopped.set()
        self.video_reset.set()
        self.video_ready.set()
        self.ready.set()
        self.changed.set()

    def release_video(self, until):
        self.video_until = max(self.video_until, until)
        self.video_ready.set()

    async def wait_for_space(self, live: bool = False) -> bool:
        if live:
            return await self.wait_for_generate_space()
        while self._idle_fill and not self.stopped.is_set():
            if self.end - min(self.cursor.values()) < self.rate * .25:
                return True
            self.changed.clear()
            await self.wait_for_playback()
        return False

    async def wait_for_generate_space(self, samples=0, size=0) -> bool:
        while not self.stopped.is_set() and not self.speech_stop.is_set():
            used = self.video_bytes()
            # Always allow one block even if a large source exceeds the byte target.
            if ((not used or used + size <= self.max_video_bytes)
                    and self.queued_samples() + samples <= self.max_samples
                    and sum(c.live for c in self.chunks) < self.max_chunks + 3):
                return True
            # Release a partial prebuffer when the next block would exceed the memory budget.
            if self.live_hold or self.pending:
                await self.flush_speech()
                continue
            self.changed.clear()
            await self.wait_for_playback()
        return False

    def played_until(self):
        return min(self.cursor['video'], self.cursor['audio'] - self.audio_lookahead)

    async def wait_played(self, until: int):
        while self.played_until() < until and not self.stopped.is_set() and not self.speech_stop.is_set():
            self.changed.clear()
            await self.wait_for_playback()

    def put(self, audio: np.ndarray, video: np.ndarray | LoopFrames, live: bool = True):
        pcm = audio if audio.dtype == np.int16 else (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        if live:
            self.live_samples += len(pcm)
        self.samples += len(pcm)
        if live and self._holding:
            self.live_hold.append((pcm, video))
            return
        if self.buffering and live:
            self.pending.append((pcm, video, live))
            self.pending_samples += len(pcm)
            if self.pending_samples >= self.recover_samples:
                self.release_buffer()
            return
        if self.buffering:
            self.release_buffer()
        self.schedule(pcm, video, live)

    def schedule(self, pcm: np.ndarray, video: np.ndarray | LoopFrames, live: bool = True):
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
                # Prime the encoder once per preview, never per speech chunk.
                self.origin = asyncio.get_running_loop().time() + (2 / self.fps if self.paced else 0)
            except RuntimeError:
                self.origin = 0
            self.ready.set()

    async def drain(self):
        self.finished = True
        self.release_buffer()
        while self.played_until() < self.end and not self.stopped.is_set():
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
        epoch = self.cancel_epoch
        index = self.cursor[kind]
        count = self.step[kind]
        loop = asyncio.get_running_loop()
        now = loop.time()
        play_index = index - self.audio_lookahead if kind == 'audio' else index
        delay = self.origin + play_index / self.rate - now
        if self.paced and kind == 'video' and index < self.end and delay > 0:
            # Only prepare existing media early. A missing chunk isn't an underrun
            # until its actual playback deadline.
            delay = max(0, delay - 2 / self.fps)
        if kind == 'audio' and delay < -.06:
            # Do not send a burst of overdue audio packets after an event-loop stall.
            self.origin -= delay
            delay = 0
        elif kind == 'video' and delay < -.08:
            # Only skip obsolete video, never skip unplayed speech.
            latest = min(self.cursor['audio'], int((now - self.origin) * self.rate))
            target = max(index, latest // count * count)
            self.skipped_video += (target - index) // count
            self.cursor[kind] = index = target
        if delay > 0:
            try:
                await asyncio.wait_for(self.stopped.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
        if self.paced and kind == 'audio':
            # The first video packet releases the audio for the same sample range.
            # Do not wait for the last fragment of a large video frame.
            while play_index >= self.video_until and not self.stopped.is_set():
                self.video_ready.clear()
                await self.video_ready.wait()
        if self.stopped.is_set():
            raise MediaStreamError

        now = loop.time()
        previous = self.last_frame_at.get(kind, now)
        self.peak_gap_ms[kind] = max(self.peak_gap_ms[kind], round((now - previous) * 1000))
        self.last_frame_at[kind] = now
        chunk = next((item for item in self.chunks if item.start <= index < item.end), None)
        if (chunk is None and index >= self.end and not self.finished and not self.buffering
                and not self._idle_fill and not self._holding and not self.speech_stop.is_set()):
            self.buffering = True
            self.underruns += 1
            self.recover_samples = min(self.start_samples, self.chunk_samples * min(self.underruns, 2))
            logger.info('WebRTC buffer underrun after %.2fs of speech (#%d)', self.spoken / self.rate,
                        self.underruns)
        if kind == 'audio':
            samples = np.zeros((1, count), dtype=np.int16)
            if chunk is not None:
                offset = index - chunk.start
                content = chunk.audio[offset:offset + count]
                samples[0, :len(content)] = content
                if chunk.live:
                    self.spoken += len(content)
                    self.report('playing')
            elif self.buffering and not self._idle_fill and not self.speech_stop.is_set():
                self.report('buffering')
            output = AudioFrame.from_ndarray(samples, format='s16', layout='mono')
            output.sample_rate = self.rate
        else:
            if chunk is not None:
                index_in_chunk = min((index - chunk.start) // count, len(chunk.video) - 1)
                image, output = await asyncio.to_thread(_video_output, chunk.video, index_in_chunk)
                if epoch == self.cancel_epoch:
                    self.last_image = image
            elif self.last_image is not None:
                output = await asyncio.to_thread(VideoFrame.from_ndarray, self.last_image, format='rgb24')
            else:
                raise MediaStreamError
            if self.on_video is not None and epoch == self.cancel_epoch:
                self.on_video(self.last_image)

        if kind == 'audio' or not self.paced or epoch == self.cancel_epoch:
            self.cursor[kind] += count
        while self.chunks and self.chunks[0].end <= self.played_until():
            self.chunks.popleft()
            self.changed.set()
        output.pts = index
        output.time_base = self.time_base
        return output


def _video_output(frames, index):
    image = np.ascontiguousarray(frames[index])
    return image, VideoFrame.from_ndarray(image, format='rgb24')


class AvatarTrack(MediaStreamTrack):
    def __init__(self, media: RtcMedia, kind: str):
        super().__init__()
        self.media = media
        self.kind = kind

    async def recv(self):
        if self.readyState != 'live':
            raise MediaStreamError
        return await self.media.frame(self.kind)
