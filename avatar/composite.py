import os
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

HEAD_SIZE = 512
MAX_LOOP_SECONDS = 45
MAX_LOOP_BYTES = 4 * 1024**3


def validate_crop(width: int, height: int, x, y, size) -> dict:
    try:
        x, y, size = int(x), int(y), int(size)
    except (TypeError, ValueError) as exc:
        raise ValueError('请框选数字人头部。') from exc
    if size < 64 or x < 0 or y < 0 or x + size > width or y + size > height:
        raise ValueError('头部框需在画面内，边长至少 64 像素。')
    return {'x': x, 'y': y, 'size': size}


def still_loop(source, width: int, height: int) -> np.ndarray:
    if width < 1 or height < 1:
        raise ValueError('静态画面尺寸无效。')
    if isinstance(source, np.ndarray):
        image = Image.fromarray(np.ascontiguousarray(source))
        close = True
    elif isinstance(source, Image.Image):
        image = source
        close = False
    else:
        image = Image.open(source)
        close = True
    try:
        fitted = ImageOps.fit(image.convert('RGB'), (width, height), Image.Resampling.LANCZOS)
        return np.asarray(fitted, dtype=np.uint8)[None, ...].copy()
    finally:
        if close:
            image.close()


def write_head(canvas_path, crop: dict, dest) -> None:
    with Image.open(canvas_path) as image:
        box = (crop['x'], crop['y'], crop['x'] + crop['size'], crop['y'] + crop['size'])
        head = image.convert('RGB').crop(box).resize((HEAD_SIZE, HEAD_SIZE), Image.Resampling.LANCZOS)
        head.save(dest, format='JPEG', quality=82)


def extract_loop(video, width: int, height: int, fps: int, max_frames: int | None = None,
                 *, dest: Path | None = None) -> np.ndarray | None:
    """Decode into the final NPY layout without buffering gigabytes on stdout."""
    if min(width, height, fps) < 1:
        return None
    frame_bytes = width * height * 3
    if max_frames is None:
        max_frames = fps * MAX_LOOP_SECONDS
    limit = min(max_frames, MAX_LOOP_BYTES // frame_bytes)
    if limit < 1:
        return None
    command = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-an',
               '-i', str(video), '-vf', f'scale={width}:{height}:flags=bicubic,fps={fps}',
               '-frames:v', str(limit), '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
    try:
        if dest is None:
            # In-memory path for small standalone callers.
            result = subprocess.run(command, capture_output=True, timeout=90)
            raw = result.stdout or b''
            if result.returncode or not raw or len(raw) % frame_bytes:
                return None
            return np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, width, 3)
        with dest.open('w+b') as out:
            def header(count):
                out.seek(0)
                np.lib.format.write_array_header_2_0(out, dict(
                    descr='|u1', fortran_order=False, shape=(count, height, width, 3)))
                out.flush()
                return out.tell()

            offset = header(0)
            result = subprocess.run(command, stdout=out, stderr=subprocess.PIPE, timeout=180)
            size = os.fstat(out.fileno()).st_size - offset
            if result.returncode or size < frame_bytes or size % frame_bytes:
                return None
            if header(size // frame_bytes) != offset:
                raise ValueError('视频缓存头长度异常。')
        return np.load(dest, mmap_mode='r')
    except (OSError, subprocess.TimeoutExpired):
        return None


def _feather_mask(size: int, feather: int) -> np.ndarray:
    yy, xx = np.mgrid[:size, :size]
    dist = np.minimum.reduce([xx, yy, size - 1 - xx, size - 1 - yy]).astype(np.float32)
    if feather <= 0:
        return np.ones((size, size, 1), dtype=np.float32)
    return np.clip(dist / feather, 0, 1)[..., None]


@lru_cache(maxsize=4)
def _weights(size: int, feather: int):
    alpha = np.repeat(_feather_mask(size, feather), 3, axis=2)
    return alpha, 1 - alpha


class LoopFrames:
    """Hold only the blended head regions. Materialize one RGB frame per video tick."""

    def __init__(self, canvas, start, count, patches=None, x=0, y=0):
        self.canvas = canvas
        self.start = start
        self.count = count
        self.patches = patches
        self.x, self.y = x, y
        self.nbytes = patches.nbytes if patches is not None else 0

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if not 0 <= index < self.count:
            raise IndexError(index)
        frame = self.canvas[(self.start + index) % len(self.canvas)]
        if self.patches is None:
            return frame
        output = np.array(frame, copy=True, order='C')
        size = self.patches.shape[1]
        output[self.y:self.y + size, self.x:self.x + size] = self.patches[index]
        return output


def blend_heads(canvas: np.ndarray, heads: np.ndarray, x: int, y: int, size: int,
                feather: int | None = None, start: int = 0) -> LoopFrames:
    if canvas.ndim == 3:
        canvas = canvas[None]
    if feather is None:
        feather = max(4, size // 16)
    alpha, inverse = _weights(size, feather)
    tmp, mixed = np.empty_like(alpha), np.empty_like(alpha)
    patches = np.empty((len(heads), size, size, 3), dtype=np.uint8)
    for offset, head in enumerate(heads):
        patch = np.asarray(Image.fromarray(head).resize((size, size), Image.Resampling.BILINEAR))
        roi = canvas[(start + offset) % len(canvas), y:y + size, x:x + size]
        np.multiply(patch, alpha, out=mixed)
        np.multiply(roi, inverse, out=tmp)
        np.add(mixed, tmp, out=mixed)
        patches[offset] = mixed
    return LoopFrames(canvas, start, len(heads), patches, x, y)


def paste_heads(canvas: np.ndarray, heads: np.ndarray, x: int, y: int, size: int,
                feather: int | None = None, start: int = 0) -> np.ndarray:
    """Materialize a complete batch for offline callers."""
    frames = blend_heads(canvas, heads, x, y, size, feather, start)
    return np.stack([frames[i] for i in range(len(frames))])
