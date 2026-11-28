import subprocess

import numpy as np
from PIL import Image, ImageOps

HEAD_SIZE = 512
MAX_LOOP_FRAMES = 300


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


def extract_loop(video, width: int, height: int, fps: int, max_frames: int = MAX_LOOP_FRAMES) -> np.ndarray | None:
    if width < 1 or height < 1 or fps < 1 or max_frames < 1:
        return None
    frame_bytes = width * height * 3
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-an',
             '-i', str(video),
             '-vf', f'scale={width}:{height}:flags=bicubic,fps={fps}',
             '-frames:v', str(max_frames),
             '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
            capture_output=True, timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    raw = result.stdout or b''
    count = len(raw) // frame_bytes
    if count < 1:
        return None
    return np.frombuffer(raw[:count * frame_bytes], dtype=np.uint8).reshape(count, height, width, 3).copy()


def _feather_mask(size: int, feather: int) -> np.ndarray:
    yy, xx = np.mgrid[:size, :size]
    dist = np.minimum.reduce([xx, yy, size - 1 - xx, size - 1 - yy]).astype(np.float32)
    if feather <= 0:
        return np.ones((size, size, 1), dtype=np.float32)
    return np.clip(dist / feather, 0, 1)[..., None]


def paste_heads(canvas: np.ndarray, heads: np.ndarray, x: int, y: int, size: int,
                feather: int | None = None, start: int = 0) -> np.ndarray:
    canvas = np.asarray(canvas)
    if feather is None:
        feather = max(4, size // 16)
    alpha = _feather_mask(size, feather)
    if canvas.ndim == 3:
        output = np.repeat(np.ascontiguousarray(canvas)[None, ...], len(heads), axis=0)
    else:
        index = (start + np.arange(len(heads))) % len(canvas)
        output = np.ascontiguousarray(canvas[index])
    for offset, head in enumerate(heads):
        patch = np.asarray(Image.fromarray(head).resize((size, size), Image.Resampling.BILINEAR))
        roi = output[offset, y:y + size, x:x + size]
        output[offset, y:y + size, x:x + size] = (patch * alpha + roi * (1 - alpha)).astype(np.uint8)
    return output
