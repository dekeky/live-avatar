import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from avatar.app import Studio, session_commands
from avatar.composite import LoopFrames, _feather_mask, blend_heads, extract_loop
from avatar.engine import SpeechResampler, VideoSpec
from avatar.protocol import SpeechRequest
from avatar.rtc import RtcMedia
from avatar.speech import SpeechInput, prefetch


def frames(n=24):
    return np.zeros((n, 8, 8, 3), dtype=np.uint8)


def stream():
    m = RtcMedia()
    m.configure(VideoSpec(16000, 25, 24))
    m.use_idle(frames(76))
    return m


class TransformTests(unittest.TestCase):
    def test_speed_keeps_state_across_uneven_pcm_packets(self):
        x = np.random.default_rng(81).normal(size=23999).astype(np.float32)
        for speed in (.5, .9, 1, 1.1, 1.2, 2):
            def convert(parts):
                converter = SpeechResampler(24000, 16000, speed)
                return np.concatenate([converter.push(part) for part in parts] + [converter.finish()])
            actual = convert(np.array_split(x, 45))
            np.testing.assert_array_equal(actual, convert([x]))
            self.assertLessEqual(abs(len(actual) - len(x) / 1.5 / speed), 1)
            self.assertGreaterEqual(len(convert([x[:1]])), 1)

    def test_lazy_paste_matches_legacy_pixels_and_wraps(self):
        rng = np.random.default_rng(4)
        body = rng.integers(256, size=(3, 256, 200, 3), dtype=np.uint8)
        heads = rng.integers(256, size=(5, 512, 512, 3), dtype=np.uint8)
        expected = body[(2 + np.arange(5)) % 3]
        alpha = _feather_mask(96, 6)
        for i, head in enumerate(heads):
            patch = np.asarray(Image.fromarray(head).resize((96, 96), Image.Resampling.BILINEAR))
            roi = expected[i, 12:108, 19:115]
            roi[:] = (patch * alpha + roi * (1 - alpha)).astype(np.uint8)
        lazy = blend_heads(body, heads, 19, 12, 96, start=2)
        self.assertLess(lazy.nbytes, expected.nbytes // 4)
        for i in range(len(heads)):
            np.testing.assert_array_equal(lazy[i], expected[i])

    def test_stream_cache_writes_all_frames_and_reopens(self):
        def fake_run(command, *, stdout, **kwargs):
            self.assertGreater(int(command[command.index('-frames:v') + 1]), 750)
            stdout.write(bytes([9]) * (752 * 8 * 8 * 3))
            stdout.flush()
            return type('Done', (), dict(returncode=0))()

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'frames.npy'
            with patch('avatar.composite.subprocess.run', side_effect=fake_run):
                result = extract_loop('video.mp4', 8, 8, 25, dest=target)
            self.assertIsInstance(result, np.memmap)
            self.assertEqual(result.shape, (752, 8, 8, 3))
            self.assertTrue((result[-1] == 9).all())
            del result


class BufferTests(unittest.IsolatedAsyncioTestCase):
    async def test_idle_is_a_view_and_cannot_consume_speech_prebuffer(self):
        m = stream()
        m.put_idle(5)
        self.assertTrue(np.shares_memory(m.idle_frames, m.chunks[0].video))
        m.start_speech()
        pcm = np.ones(15360, np.float32)
        await m.enqueue(pcm, frames())
        self.assertFalse(any(c.live for c in m.chunks))
        await m.enqueue(pcm, frames())
        self.assertEqual(sum(c.live for c in m.chunks), 2)
        self.assertLessEqual(m.chunks[1].start, 6400)
        self.assertEqual(m.queued_samples(), 30720)

    async def test_short_live_eof_does_not_lose_tail(self):
        m = stream()
        m.put_idle(1)
        m.start_speech()
        await m.enqueue(np.ones(320, np.float32), frames(1))
        await m.flush_speech()
        self.assertTrue(m.chunks[-1].live)
        m.buffering = True
        before = m.end
        await m.enqueue(np.ones(640, np.float32), frames(1))
        self.assertEqual(m.end, before)
        await m.flush_speech()
        self.assertEqual(m.end, before + 640)
        self.assertEqual(m.live_samples, 960)

    async def test_rebuffer_resumes_after_one_block_first_time(self):
        m = stream()
        m.release_buffer()
        await m.frame('audio')
        self.assertEqual(m.underruns, 1)
        await m.enqueue(np.ones(15360, np.float32), frames())
        self.assertFalse(m.buffering)
        self.assertEqual(m.chunks[0].start, 640)

    async def test_cancel_releases_byte_backpressure_and_no_stale_audio(self):
        m = stream()
        m.put_idle(3)
        m.start_speech()
        m.max_video_bytes = frames().nbytes + 1
        pcm = np.ones(15360, np.float32)
        await m.enqueue(pcm, frames())
        waiting = asyncio.create_task(m.enqueue(pcm, frames()))
        await asyncio.sleep(.01)
        self.assertFalse(waiting.done())
        m.cancel_speech()
        self.assertFalse(await asyncio.wait_for(waiting, .3))
        self.assertEqual(m.queued_samples(), 0)
        self.assertFalse(m.live_hold or m.pending)
        self.assertTrue(all(not c.live for c in m.chunks))
        m.stop()
        await m._idle_task

    async def test_video_skips_only_obsolete_frames(self):
        m = stream()
        m.put_idle(24)
        m.cursor['audio'] = 6400
        m.origin -= .4
        video = await m.frame('video')
        self.assertEqual(video.pts, 6400)
        self.assertEqual(m.skipped_video, 10)
        self.assertEqual(m.cursor['audio'], 6400)

    async def test_full_prefetch_queue_never_blocks_cancellation(self):
        closed = asyncio.Event()

        async def endless():
            try:
                while True:
                    yield 4
            finally:
                closed.set()

        async with prefetch(endless(), 1):
            await asyncio.sleep(.01)
        self.assertTrue(closed.is_set())


class FakeSocket:
    def __init__(self):
        self.inputs = asyncio.Queue()
        self.outputs = asyncio.Queue()

    async def send_json(self, event):
        await self.outputs.put(event)

    async def receive_json(self):
        return await self.inputs.get()

    async def until(self, kind):
        while True:
            message = await asyncio.wait_for(self.outputs.get(), 3)
            if message['type'] == kind:
                return message
            if message['type'] in ('error', 'cancelled'):
                raise AssertionError(message)


class StudioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with patch.dict(os.environ, AVATAR_MODE='voice'):
            self.studio = Studio()
        self.studio.spec = VideoSpec(16000, 25, 24)
        self.socket = FakeSocket()
        self.media = stream()
        self.media.start_idle()
        self.tasks = []
        self.calls = []
        test = self

        class FakeSpeech:
            async def astream(self, client, request, text):
                test.calls.append(text)
                for _ in range(2):
                    yield np.ones(1600, np.float32), 16000
        self.studio.tts = FakeSpeech()

    async def asyncTearDown(self):
        self.media.stop()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.media._idle_task:
            await self.media._idle_task
        self.studio.executor.shutdown()

    def run_session(self):
        async def consumer(kind):
            while not self.media.stopped.is_set():
                await self.media.frame(kind)
        self.tasks = [asyncio.create_task(consumer(kind)) for kind in ('audio', 'video')]
        self.tasks.append(asyncio.create_task(session_commands(
            self.socket, self.studio, self.media, None, None, None, None)))

    async def test_two_text_deliveries_one_request_one_done(self):
        self.run_session()
        send = self.socket.inputs.put_nowait
        send(dict(type='speak', request=dict(text='第一段'), continuous=True))
        send(dict(type='append', text='第二段'))
        send(dict(type='finish'))
        done = await self.socket.until('done')
        self.assertEqual(self.calls, ['第一段', '第二段'])
        self.assertAlmostEqual(done['seconds'], .4)
        self.assertEqual(self.media.spoken, 6400)
        self.assertEqual(self.media.underruns, 0)

    async def test_new_speak_interrupts_playback_on_same_connection(self):
        self.run_session()
        send = self.socket.inputs.put_nowait
        send(dict(type='speak', request=dict(text='原文'), continuous=True))

        async def wait_for_audio():
            while not self.media.spoken:
                await asyncio.sleep(.01)

        await asyncio.wait_for(wait_for_audio(), 3)
        epoch = self.media.cancel_epoch
        send(dict(type='speak', request=dict(text='新文'), continuous=True))
        send(dict(type='append', text='续文'))
        send(dict(type='finish'))
        done = await self.socket.until('done')
        self.assertGreater(self.media.cancel_epoch, epoch)
        self.assertEqual(self.calls, ['原文', '新文', '续文'])
        self.assertAlmostEqual(done['seconds'], .4)
        self.assertEqual(self.media.spoken, 6400)

    async def test_invalid_speak_preserves_current_turn(self):
        self.run_session()
        send = self.socket.inputs.put_nowait
        send(dict(type='speak', request=dict(text='原文'), continuous=True))
        await self.socket.until('status')
        send(dict(type='speak', request=dict(text='')))
        send(dict(type='finish'))
        await self.socket.until('error')
        await self.socket.until('done')
        self.assertEqual(self.calls, ['原文'])

    async def test_cancel_while_tts_blocked_then_restart(self):
        started, closed = asyncio.Event(), asyncio.Event()
        original = self.studio.tts

        class Slow:
            async def astream(self, *args):
                try:
                    started.set()
                    await asyncio.sleep(60)
                    yield np.ones(1600, np.float32), 16000
                finally:
                    closed.set()

        self.studio.tts = Slow()
        self.run_session()
        send = self.socket.inputs.put_nowait
        send(dict(type='speak', request=dict(text='取消')))
        await asyncio.wait_for(started.wait(), 1)
        send(dict(type='cancel'))
        await self.socket.until('cancelled')
        self.assertTrue(closed.is_set())
        self.assertFalse(self.studio.lock.locked())
        self.studio.tts = original
        send(dict(type='speak', request=dict(text='继续', speed=2)))
        done = await self.socket.until('done')
        self.assertAlmostEqual(done['seconds'], .1)
        self.assertEqual(self.calls, ['继续'])

    async def test_variable_speed_yields_before_section_ends(self):
        class LongSpeech:
            async def astream(self, *args):
                yield np.ones(24000, np.float32), 16000
                await asyncio.sleep(60)
        self.studio.tts = LongSpeech()
        iterator = self.studio.audio_blocks(SpeechRequest(text='长文', speed=1.2), None)
        first = await asyncio.wait_for(anext(iterator), 1)
        self.assertEqual(len(first), 15360)
        await iterator.aclose()

    async def test_short_first_fragment_is_flushed_while_waiting_for_llm(self):
        incoming = SpeechInput()
        iterator = self.studio.audio_blocks(SpeechRequest(text='首段'), incoming)
        first = await asyncio.wait_for(anext(iterator), 1)
        self.assertEqual(len(first), 3200)
        self.assertIsNone(await anext(iterator))
        incoming.append('结尾')
        incoming.finish()
        self.assertEqual(len(await anext(iterator)), 3200)
        await iterator.aclose()


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_stops_generator_before_reusing_model(self):
        import threading
        from avatar import tts_worker as worker
        closed = []
        threads = set()

        class Model:
            def generate_custom_voice_streaming(self, **kwargs):
                try:
                    for _ in range(6):
                        threads.add(threading.get_ident())
                        yield np.ones(600, np.float32), 24000, None
                finally:
                    closed.append(kwargs['text'])
                    threads.add(threading.get_ident())

        with patch.object(worker, 'warm_model', return_value=Model()):
            async with worker.lifespan(worker.app):
                first = worker.synthesize(SpeechRequest(text='取消')).body_iterator
                await anext(first)
                await first.aclose()
                second = worker.synthesize(SpeechRequest(text='继续')).body_iterator
                parts = [piece async for piece in second]
                self.assertEqual(len(parts), 8)
                self.assertEqual(closed, ['取消', '继续'])
                self.assertEqual(len(threads), 1)
                self.assertNotIn(threading.get_ident(), threads)

    async def test_binary_stream_handles_split_headers_and_truncation(self):
        import struct
        import aiohttp
        from aiohttp import web
        from avatar.engine import LocalQwen, SetupError

        async def audio(request):
            payload = await request.json()
            self.assertNotIn('speed', payload)
            response = web.StreamResponse()
            await response.prepare(request)
            packet = struct.pack('<IIhhI', 24000, 2, 16384, -8192, 0)
            for piece in (packet[:1], packet[1:5], packet[5:10]):
                await response.write(piece)
            if payload['text'] == '正常':
                await response.write(packet[10:])
            await response.write_eof()
            return response

        app = web.Application()
        app.router.add_post('/synthesize', audio)
        async with self._server(app) as url:
            engine = LocalQwen()
            engine.url = url
            req = SpeechRequest(text='测试', speed=1.2)
            async with aiohttp.ClientSession() as client:
                blocks = [item async for item in engine.astream(client, req, '正常')]
                self.assertEqual(blocks[0][1], 24000)
                np.testing.assert_allclose(blocks[0][0], [.5, -.25])
                with self.assertRaises(SetupError):
                    await anext(engine.astream(client, req, '中断'))

    @staticmethod
    @asynccontextmanager
    async def _server(app):
        from aiohttp import web
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, '127.0.0.1', 0)
            await site.start()
            yield 'http://127.0.0.1:' + str(runner.addresses[0][1])
        finally:
            await runner.cleanup()
