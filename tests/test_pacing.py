import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
from aiortc import RTCRtpSender
from aiortc.codecs import CODECS, vpx
from aiortc.mediastreams import MediaStreamError
from aiortc.rtp import RTCP_PSFB_APP, RtcpPsfbPacket, pack_remb_fci

from avatar.engine import VideoSpec
from avatar.pacing import VideoPacer
from avatar.rtc import AvatarTrack, RtcMedia


class PacingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.media = m = RtcMedia()
        m.configure(VideoSpec(16000, 25, 24))
        self.transport = SimpleNamespace(_send_rtp=AsyncMock(), state='connected')
        self.audio = SimpleNamespace(_next_encoded_frame=AsyncMock())
        self.source = SimpleNamespace(
            _ssrc=12, transport=self.transport, _next_encoded_frame=AsyncMock(),
            _handle_rtcp_packet=AsyncMock(), _send_keyframe=Mock(),
        )
        with patch.dict(os.environ, AVATAR_RTC_PACING_MS='24'):
            self.pacer = VideoPacer.install(self.source, self.audio, m)
        self.addAsyncCleanup(self.pacer.close)
        self.addCleanup(m.stop)

    def setup_frame(self, late=0):
        self.media.origin = 1
        self.media.cursor['video'] = 640
        self.pacer.loop = SimpleNamespace(time=lambda: self.now)
        self.now = 1 + late
        self.pacer.target = 3000000
        self.pacer.encode.return_value = SimpleNamespace(payloads=[bytes(1200)] * 10)

    async def test_absolute_deadlines_first_packet_releases_audio(self):
        self.setup_frame()
        pauses = []

        async def sleep(seconds):
            self.assertEqual(self.media.video_until, 640)
            pauses.append(seconds)
            self.now += seconds + .0005

        await self.source._next_encoded_frame(None)
        self.assertEqual(self.media.video_until, 0)
        with patch('avatar.pacing.asyncio.sleep', sleep):
            for i in range(10):
                await self.transport._send_rtp(bytes([128, 224 if i == 9 else 96]))
        self.assertEqual(self.pacer.transmit.await_count, 10)
        self.assertEqual(len(pauses), 9)
        self.assertAlmostEqual(self.now - 1, .024 * .9 + .0005)
        self.assertEqual(self.pacer.spread, 1)
        self.assertIsNone(self.pacer.video_task)

    async def test_retransmit_audio_and_control_tasks_bypass_video_pacing(self):
        self.setup_frame()
        await self.source._next_encoded_frame(None)
        for packet in [b'\x80\x60', b'\x80\xef', b'\x80\xc8']:
            await asyncio.create_task(self.transport._send_rtp(packet))
        self.assertEqual(self.media.video_until, 0)
        self.assertEqual(self.pacer.transmit.await_count, 3)
        self.assertEqual(self.pacer.sent, 0)

    async def test_no_pacing_debt_for_late_frames(self):
        self.setup_frame(late=.05)
        await self.source._next_encoded_frame(None)
        await self.transport._send_rtp(b'\x80\x60')
        await self.transport._send_rtp(b'\x80\xe0')
        self.assertEqual(self.pacer.spread, 0)
        self.assertEqual(self.pacer.late, 1)
        self.assertEqual(self.pacer.transmit.await_count, 2)

    async def test_stop_wakes_blocked_audio(self):
        m = self.media
        m.release_buffer()
        m.origin -= .08
        waiting = asyncio.create_task(m.frame('audio'))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        m.stop()
        with self.assertRaises(MediaStreamError):
            await asyncio.wait_for(waiting, .5)

    async def test_only_buffered_first_audio_block_is_compensated(self):
        self.media.cursor['audio'] = 320
        self.pacer.encode_audio.return_value = None
        await self.audio._next_encoded_frame(None)
        self.assertEqual(self.media.audio_lookahead, 320)
        self.assertIs(self.audio._next_encoded_frame, self.pacer.encode_audio)

    async def test_cancel_discards_prefetched_video_and_requests_keyframe(self):
        self.setup_frame()
        self.pacer.pending = asyncio.create_task(self.pacer.prepare(None))
        await self.pacer.pending
        self.media.cancel_speech()
        self.assertIsNone(await self.source._next_encoded_frame(None))
        self.assertEqual(self.media.cursor['video'], self.media.video_until)
        self.media.cursor['video'] = 640
        self.assertIsNotNone(await self.source._next_encoded_frame(None))
        self.source._send_keyframe.assert_called_once()
        self.pacer.transmit.assert_not_awaited()

    async def test_rate_reduction_immediate_and_rise_debounced(self):
        self.setup_frame()

        async def report(rate, ssrc=12):
            await self.source._handle_rtcp_packet(RtcpPsfbPacket(
                fmt=RTCP_PSFB_APP, ssrc=55, media_ssrc=0, fci=pack_remb_fci(rate, [ssrc])))

        with patch.object(vpx, 'MIN_BITRATE', 500000), patch.object(vpx, 'MAX_BITRATE', 8000000):
            await report(1500000)
            await report(3000000)
            self.assertEqual(self.pacer.target, 1500000)
            self.assertEqual(self.pacer.held, 1)
            await report(1000000)
            self.assertEqual(self.pacer.target, 1000000)
            await report(7000000, ssrc=23)
            self.assertEqual(self.pacer.target, 1000000)
            self.now += 2.1
            await report(3000000)
            self.assertEqual(self.pacer.target, 3000000)
            self.assertEqual(self.pacer.feedback.await_count, 4)

    async def test_zero_disables_hooks(self):
        media = RtcMedia()
        with patch.dict(os.environ, AVATAR_RTC_PACING_MS='0'):
            self.assertIsNone(VideoPacer.install(None, None, media))
        self.assertFalse(media.paced)

    async def test_real_rtp_loop_first_video_packet_precedes_matching_opus(self):
        m = RtcMedia()
        m.configure(VideoSpec(16000, 25, 24))
        packets = []
        done = asyncio.Event()

        async def record(data):
            packets.append((int.from_bytes(data[8:12], 'big'), int.from_bytes(data[4:8], 'big')))
            if sum(ssrc == audio._ssrc for ssrc, _ in packets) >= 8:
                done.set()

        transport = SimpleNamespace(_send_rtp=record, state='connected')
        video, audio = [RTCRtpSender(AvatarTrack(m, kind), transport) for kind in ('video', 'audio')]
        with patch.dict(os.environ, AVATAR_RTC_PACING_MS='24'):
            pacer = VideoPacer.install(video, audio, m)
        self.assertIsNotNone(pacer)
        frames = np.random.default_rng(42).integers(256, size=(8, 128, 128, 3), dtype=np.uint8)
        m.put(np.zeros(8 * 640, dtype=np.int16), frames)
        m.release_buffer()
        tasks = [
            asyncio.create_task(sender._run_rtp(next(c for c in CODECS[sender.kind]
                                                     if c.mimeType.lower() == mime)))
            for sender, mime in [(audio, 'audio/opus'), (video, 'video/vp8')]]
        try:
            await asyncio.wait_for(done.wait(), 3)
            first = {}
            sounds = []
            for i, (ssrc, ts) in enumerate(packets):
                if ssrc == video._ssrc:
                    first.setdefault(ts, i)
                else:
                    sounds.append(i)
            self.assertGreaterEqual(len(first), 4)
            self.assertTrue(all(pos < sounds[i * 2] for i, pos in enumerate(list(first.values())[:4])))
            self.assertGreater(pacer.spread, 0)
        finally:
            m.stop()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await pacer.close()
        self.assertIs(transport._send_rtp, record)
        self.assertIsNone(pacer.pending)
