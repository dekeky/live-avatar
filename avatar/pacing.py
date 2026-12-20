"""Session-local aiortc adapter. Keep RTP packetisation, SRTP and RTCP in aiortc."""
import asyncio
import logging
import os
import sys

from aiortc.codecs import vpx
from aiortc.mediastreams import MediaStreamError
from aiortc.rtp import RTCP_PSFB_APP, RtcpPsfbPacket, unpack_remb_fci

logger = logging.getLogger('uvicorn.error').getChild(__name__)


class VideoPacer:
    """Encode one frame ahead and pace only the original video sender's task."""

    def __init__(self, sender, audio, media, window_ms):
        self.sender = sender
        self.audio = audio
        self.encode_audio = audio._next_encoded_frame
        self.epoch = media.cancel_epoch
        self.transport = sender.transport
        self.media = media
        self.loop = asyncio.get_running_loop()
        self.window = window_ms / 1000
        self.target = vpx.DEFAULT_BITRATE
        self.raise_after = 0
        self.pending = self.video_task = None
        self.timer = None
        self.frames = self.spread = self.late = 0
        self.reports = self.held = self.changes = 0
        self.encode = sender._next_encoded_frame
        self.transmit = self.transport._send_rtp
        self.feedback = sender._handle_rtcp_packet

    @classmethod
    def install(cls, sender, audio, media):
        window_ms = int(os.getenv('AVATAR_RTC_PACING_MS', '24'))
        if window_ms <= 0:
            return None
        # aiortc 1.x has no public packet pacing API. Never patch a class or
        # replace the native RTP loop. Unsupported versions keep native sending.
        try:
            pacer = cls(sender, audio, media, window_ms)
        except AttributeError:
            logger.warning('Video pacing unavailable with this aiortc version')
            return None
        if sys.platform == 'win32':
            # The default Windows timer can round 1 ms waits up to ~16 ms.
            import ctypes
            try:
                timer = ctypes.WinDLL('winmm')
                if timer.timeBeginPeriod(1) == 0:
                    pacer.timer = timer
            except OSError:
                logger.warning('Windows timer resolution could not be adjusted')
        audio._next_encoded_frame = pacer.prime_audio
        sender._next_encoded_frame = pacer.next_frame
        sender._handle_rtcp_packet = pacer.handle_feedback
        sender.transport._send_rtp = pacer.send
        media.paced = True
        return pacer

    async def prime_audio(self, codec):
        # Some resamplers consume a full input block before emitting RTP.
        # Measure that lead once, instead of assuming a particular audio codec.
        frame = await self.encode_audio(codec)
        if frame is None and self.media.cursor['audio'] == self.media.step['audio']:
            self.media.audio_lookahead = self.media.step['audio']
        self.audio._next_encoded_frame = self.encode_audio
        return frame

    async def handle_feedback(self, packet):
        # aiortc recreates both VP8 and H.264 codecs for changes over 10%.
        # Apply reductions immediately, avoid bouncing back on a transient rise.
        if isinstance(packet, RtcpPsfbPacket) and packet.fmt == RTCP_PSFB_APP:
            try:
                rate, sources = unpack_remb_fci(packet.fci)
            except ValueError:
                return await self.feedback(packet)
            if self.sender._ssrc in sources:
                self.reports += 1
                rate = min(vpx.MAX_BITRATE, max(vpx.MIN_BITRATE, rate))
                now = self.loop.time()
                if rate > self.target and now < self.raise_after:
                    self.held += 1
                    return
                if abs(rate - self.target) > .1 * self.target:
                    self.raise_after = now + 2
                    self.changes += 1
                    logger.debug('WebRTC video REMB target %d -> %d bps', self.target, rate)
                    self.target = rate
        await self.feedback(packet)

    async def prepare(self, codec):
        epoch = self.media.cancel_epoch
        if self.epoch != epoch:
            self.epoch = epoch
            self.sender._send_keyframe()
        frame = await self.encode(codec)
        return epoch, self.media.cursor['video'], frame

    async def next_frame(self, codec):
        media = self.media
        try:
            task, self.pending = self.pending, None
            epoch, until, frame = await (task or self.prepare(codec))
            if frame is None or epoch != media.cancel_epoch:
                return None
            # While this frame waits for its shared deadline or is in flight,
            # encode at most one successor. Never run the encoder concurrently.
            if until < media.end:
                self.pending = self.loop.create_task(self.prepare(codec))
            interval = 1 / media.fps
            due = media.origin + until / media.rate - interval
            delay = due - self.loop.time()
            if delay > 0:
                media.video_reset.clear()
                try:
                    await asyncio.wait_for(media.video_reset.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
            if media.stopped.is_set():
                raise MediaStreamError
            if epoch != media.cancel_epoch:
                return None
            self.frames += 1
            self.video_task = asyncio.current_task()
            self.until = until
            self.start = self.loop.time()
            self.sizes = iter(map(len, frame.payloads))
            self.sent = 0
            self.did_wait = False
            size = sum(map(len, frame.payloads))
            # Keep a guard before the next frame. Late frames do not accumulate
            # pacing debt; small frames use less of the available window.
            remaining = due + interval - self.start - .002
            if remaining <= 0:
                self.late += 1
            span = max(0, min(self.window, .65 * interval, remaining, 8 * size / self.target))
            self.seconds_per_byte = span / max(1, size)
            return frame
        except Exception:
            media.stop()  # also wake any audio blocked on a failed video encoder
            raise

    async def send(self, data):
        # Audio, RTCP and retransmissions run in other tasks, even on the same
        # bundled transport. Sleep *after* sending so the next packet receives
        # a fresh abs-send-time from aiortc. No packet queue or RTP rewriting.
        if asyncio.current_task() is not self.video_task:
            return await self.transmit(data)
        try:
            if not self.sent:
                self.media.release_video(self.until)
            await self.transmit(data)
            if data[1] & 0x80:  # RTP marker, last packet of this video frame
                self.video_task = None
                return
            self.sent += next(self.sizes)
            delay = self.start + self.sent * self.seconds_per_byte - self.loop.time()
            if delay >= .001:
                if not self.did_wait:
                    self.spread += 1
                    self.did_wait = True
                await asyncio.sleep(delay)
        except Exception:
            self.media.stop()
            raise

    async def close(self):
        self.media.paced = False
        self.audio._next_encoded_frame = self.encode_audio
        self.sender._next_encoded_frame = self.encode
        self.sender._handle_rtcp_packet = self.feedback
        self.transport._send_rtp = self.transmit
        if self.timer is not None:
            self.timer.timeEndPeriod(1)
            self.timer = None
        if self.pending is not None:
            self.pending.cancel()
            await asyncio.gather(self.pending, return_exceptions=True)
            self.pending = None
        logger.info('WebRTC pacing frames=%d spread=%d late=%d remb=%d target=%d changes=%d held=%d',
                    self.frames, self.spread, self.late, self.reports, self.target, self.changes, self.held)
