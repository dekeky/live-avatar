import json
import unittest
from unittest.mock import patch
from urllib.error import URLError

import numpy as np
from pydantic import ValidationError

from avatar.engine import LocalQwen, SetupError, speed_audio
from avatar.protocol import SpeechRequest


class SpeedAudioTests(unittest.TestCase):
    def test_speech_request_default_speed(self):
        self.assertEqual(SpeechRequest(text='你好').speed, 1.0)

    def test_speech_request_rejects_speed_out_of_range(self):
        with self.assertRaises(ValidationError):
            SpeechRequest(text='你好', speed=0.49)
        with self.assertRaises(ValidationError):
            SpeechRequest(text='你好', speed=2.01)

    def test_speech_request_accepts_bounds(self):
        self.assertEqual(SpeechRequest(text='你好', speed=0.5).speed, 0.5)
        self.assertEqual(SpeechRequest(text='你好', speed=1.1).speed, 1.1)
        self.assertEqual(SpeechRequest(text='你好', speed=2.0).speed, 2.0)

    def test_speed_audio_shortens_when_faster(self):
        audio = np.ones(24000, dtype=np.float32)
        out = speed_audio(audio, 1.5)
        self.assertAlmostEqual(len(out) / len(audio), 1 / 1.5, delta=0.02)

    def test_speed_audio_lengthens_when_slower(self):
        audio = np.ones(24000, dtype=np.float32)
        out = speed_audio(audio, 0.8)
        self.assertAlmostEqual(len(out) / len(audio), 1 / 0.8, delta=0.02)

    def test_speed_audio_identity_at_one(self):
        audio = np.linspace(-0.2, 0.2, 8000, dtype=np.float32)
        out = speed_audio(audio, 1.0)
        self.assertTrue(np.array_equal(out, audio))

    def test_speed_audio_handles_short_pcm(self):
        empty = speed_audio(np.zeros(0, dtype=np.float32), 2.0)
        self.assertEqual(len(empty), 0)
        one = speed_audio(np.ones(1, dtype=np.float32), 2.0)
        self.assertGreaterEqual(len(one), 0)
        self.assertTrue(np.isfinite(one).all())

    def test_local_qwen_tts_payload_excludes_speed(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured['body'] = json.loads(request.data.decode('utf-8'))
            raise URLError('stop')

        with patch('avatar.engine.urlopen', side_effect=fake_urlopen):
            with self.assertRaises(SetupError):
                list(LocalQwen().stream(SpeechRequest(text='你好', speed=1.5), '你好'))
        self.assertEqual(captured['body']['text'], '你好')
        self.assertNotIn('speed', captured['body'])


if __name__ == '__main__':
    unittest.main()
