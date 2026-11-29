import asyncio
import unittest

import numpy as np

from avatar.engine import VideoSpec
from avatar.rtc import RtcMedia


def marked_loop(count, marker_channel=0):
    frames = np.zeros((count, 6, 6, 3), dtype=np.uint8)
    for index in range(count):
        frames[index, :, :, marker_channel] = index + 1
    return frames


class StreamBufferTests(unittest.TestCase):
    def media(self):
        media = RtcMedia()
        media.configure(VideoSpec(16000, 25, 16))
        return media

    def test_idle_starts_playback_without_waiting_for_speech(self):
        media = self.media()
        media.use_idle(marked_loop(4))
        media.put_idle(2)
        self.assertTrue(media.ready.is_set())
        self.assertEqual(len(media.chunks), 1)
        self.assertFalse(media.chunks[0].live)
        self.assertEqual(media.live_samples, 0)

    def test_live_appends_after_current_idle_cycle(self):
        media = self.media()
        media.use_idle(marked_loop(5))
        media.put_idle(2)
        asyncio.run(media.splice_to_live())
        live = np.full((2, 6, 6, 3), 200, dtype=np.uint8)
        media.put(np.zeros(2 * 640, dtype=np.float32), live)
        frames = np.concatenate([chunk.video for chunk in media.chunks], axis=0)
        self.assertEqual(len(frames), 7)
        self.assertEqual([int(frame[0, 0, 0]) for frame in frames[:5]], [1, 2, 3, 4, 5])
        self.assertEqual(int(frames[5, 0, 0, 1]), 200)
        self.assertFalse(media.chunks[0].live)
        self.assertTrue(media.chunks[-1].live)
        self.assertEqual(media.live_samples, 1280)

    def test_close_idle_cycle_at_boundary_adds_nothing(self):
        media = self.media()
        media.use_idle(marked_loop(3))
        media.put_idle(3)
        before = len(media.chunks)
        media.close_idle_cycle()
        self.assertEqual(len(media.chunks), before)

    def test_resume_idle_after_live_keeps_stream_open(self):
        async def run():
            media = self.media()
            media.use_idle(marked_loop(3))
            media.put(np.zeros(640, dtype=np.float32), np.full((1, 6, 6, 3), 8, dtype=np.uint8))
            media.resume_idle()
            self.assertFalse(media.finished)
            self.assertTrue(media._idle_fill)
            media.stop()
            await asyncio.sleep(0)
        asyncio.run(run())

    def test_live_holds_off_send_queue_until_idle_cycle_is_queued(self):
        media = self.media()
        media.use_idle(marked_loop(5))
        media.put_idle(2)
        media.begin_hold()
        media.put(np.zeros(640, dtype=np.float32), np.full((1, 6, 6, 3), 201, dtype=np.uint8))
        media.put(np.zeros(640, dtype=np.float32), np.full((1, 6, 6, 3), 202, dtype=np.uint8))
        queued = np.concatenate([chunk.video for chunk in media.chunks], axis=0)
        self.assertEqual(len(queued), 2)
        self.assertEqual(int(queued[-1, 0, 0, 0]), 2)
        self.assertEqual(len(media.live_hold), 2)
        media.close_idle_cycle()
        media.flush_hold()
        frames = np.concatenate([chunk.video for chunk in media.chunks], axis=0)
        self.assertEqual(len(frames), 7)
        self.assertEqual([int(frame[0, 0, 0]) for frame in frames[:5]], [1, 2, 3, 4, 5])
        self.assertEqual(int(frames[5, 0, 0, 0]), 201)
        self.assertEqual(int(frames[6, 0, 0, 0]), 202)
        self.assertFalse(media._holding)

    def test_generate_space_does_not_wait_on_send_queue_while_holding(self):
        async def run():
            media = self.media()
            media.use_idle(marked_loop(80))
            while len(media.chunks) < media.max_chunks:
                media.put_idle(media.chunk_frames)
            media.begin_hold()
            self.assertTrue(await asyncio.wait_for(media.wait_for_generate_space(), 0.2))
            media.stop()
        asyncio.run(run())

    def test_idle_after_live_goes_to_buffer_end(self):
        media = self.media()
        media.use_idle(marked_loop(3, marker_channel=2))
        live = np.full((1, 6, 6, 3), 40, dtype=np.uint8)
        media.put(np.zeros(640, dtype=np.float32), live)
        media.put_idle(3)
        frames = np.concatenate([chunk.video for chunk in media.chunks], axis=0)
        self.assertEqual(int(frames[0].max()), 40)
        self.assertEqual([int(frame[0, 0, 2]) for frame in frames[1:]], [1, 2, 3])
        self.assertTrue(media.chunks[0].live)
        self.assertFalse(media.chunks[-1].live)


class IdleCacheTests(unittest.TestCase):
    def test_load_idle_caches_and_clears_on_update(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from PIL import Image
        from avatar.characters import CharacterCatalog

        def jpeg_bytes(width=400, height=300, color='#336699'):
            buffer = io.BytesIO()
            Image.new('RGB', (width, height), color).save(buffer, format='JPEG')
            return buffer.getvalue()

        with tempfile.TemporaryDirectory() as directory:
            catalog = CharacterCatalog(Path(directory))
            frame = jpeg_bytes()
            with patch('avatar.characters._first_frame', return_value=frame):
                character = catalog.create('李娜', b'idle', 'idle.mp4', b'work', 'work.mp4')
            idle = np.zeros((2, 300, 400, 3), dtype=np.uint8)
            idle[1] = 7
            with patch('avatar.characters.extract_loop', return_value=idle) as extract:
                loaded = np.array(catalog.load_idle(character, fps=25))
                self.assertEqual(int(loaded[1, 0, 0, 0]), 7)
                again = np.array(catalog.load_idle(character, fps=25))
                self.assertEqual(extract.call_count, 1)
                np.testing.assert_array_equal(again, idle)
            self.assertTrue((catalog.root / character.id / 'idle.npy').is_file())
            with patch('avatar.characters._first_frame', return_value=jpeg_bytes(color='#112233')):
                catalog.update(character.id, idle=(b'new-idle', 'wait.mp4'))
            self.assertFalse((catalog.root / character.id / 'idle.npy').is_file())


if __name__ == '__main__':
    unittest.main()
