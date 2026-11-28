import unittest

import numpy as np
from PIL import Image

from avatar.composite import paste_heads, validate_crop, write_head


class CompositeTests(unittest.TestCase):
    def test_validate_crop_in_bounds(self):
        self.assertEqual(validate_crop(400, 300, 10, 20, 100), {'x': 10, 'y': 20, 'size': 100})

    def test_validate_crop_rejects_oob(self):
        with self.assertRaises(ValueError) as raised:
            validate_crop(400, 300, 0, 0, 400)
        self.assertEqual(str(raised.exception), '头部框需在画面内，边长至少 64 像素。')

    def test_write_head_is_512(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            canvas = Path(directory) / 'canvas.jpg'
            head = Path(directory) / 'head.jpg'
            Image.new('RGB', (400, 300), '#224466').save(canvas, 'JPEG')
            write_head(canvas, {'x': 20, 'y': 10, 'size': 128}, head)
            with Image.open(head) as image:
                self.assertEqual(image.size, (512, 512))

    def test_paste_heads_writes_into_box(self):
        canvas = np.zeros((200, 200, 3), dtype=np.uint8)
        heads = np.full((2, 512, 512, 3), 255, dtype=np.uint8)
        out = paste_heads(canvas, heads, 10, 20, 80, feather=1)
        self.assertEqual(out.shape, (2, 200, 200, 3))
        self.assertGreater(int(out[0, 50, 40].mean()), 200)
        self.assertEqual(int(out[0, 0, 0].mean()), 0)

    def test_paste_heads_cycles_body_frames(self):
        loop = np.zeros((3, 100, 100, 3), dtype=np.uint8)
        loop[0, 0, 0] = 11
        loop[1, 0, 0] = 22
        loop[2, 0, 0] = 33
        heads = np.full((4, 512, 512, 3), 255, dtype=np.uint8)
        out = paste_heads(loop, heads, 10, 10, 64, feather=0, start=1)
        self.assertEqual(out.shape, (4, 100, 100, 3))
        self.assertEqual(int(out[0, 0, 0, 0]), 22)
        self.assertEqual(int(out[1, 0, 0, 0]), 33)
        self.assertEqual(int(out[2, 0, 0, 0]), 11)
        self.assertEqual(int(out[3, 0, 0, 0]), 22)

    def test_extract_loop_reshapes_raw(self):
        from unittest.mock import patch
        from avatar.composite import extract_loop
        frames = np.arange(2 * 4 * 6 * 3, dtype=np.uint8).reshape(2, 4, 6, 3)
        completed = type('Completed', (), {'returncode': 0, 'stdout': frames.tobytes(), 'stderr': b''})()
        with patch('avatar.composite.subprocess.run', return_value=completed):
            loaded = extract_loop('work.mp4', 6, 4, 25, max_frames=10)
        np.testing.assert_array_equal(loaded, frames)

    def test_extract_loop_none_when_empty(self):
        from unittest.mock import patch
        from avatar.composite import extract_loop
        completed = type('Completed', (), {'returncode': 1, 'stdout': b'', 'stderr': b''})()
        with patch('avatar.composite.subprocess.run', return_value=completed):
            self.assertIsNone(extract_loop('work.mp4', 6, 4, 25))
