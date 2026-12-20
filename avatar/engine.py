import io
import math
import os
import struct
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import aiohttp
import av
import numpy as np
from PIL import Image, ImageDraw, ImageOps
from scipy.signal import resample_poly

from .protocol import SpeechRequest

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_DEFAULT = ROOT / 'vendor' / 'SoulX-FlashHead'


class SetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class VideoSpec:
    sample_rate: int
    fps: int
    frames_per_chunk: int

    @property
    def chunk_samples(self) -> int:
        if self.sample_rate % self.fps:
            raise SetupError('FlashHead 的采样率必须能被帧率整除。')
        return self.frames_per_chunk * (self.sample_rate // self.fps)


def jpeg(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format='JPEG', quality=82)
    return output.getvalue()


def _still_to_jpeg(raw: bytes) -> bytes:
    with Image.open(io.BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP')) as image:
        if min(image.size) < 64 or image.width * image.height > 16_000_000:
            raise ValueError('请选择边长至少 64 像素、总像素不超过 1600 万的图片。')
        image = ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        return jpeg(image)


def _video_suffix(raw: bytes) -> str:
    head = raw[:64]
    if b'ftyp' in head:
        return '.mp4'
    if head.startswith(b'\x1a\x45\xdf\xa3'):
        return '.webm'
    if head.startswith(b'RIFF') and b'AVI' in head[:16]:
        return '.avi'
    return '.bin'


def _extract_frame(raw: bytes, stamps: tuple[str, ...]) -> bytes | None:
    src_path = out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=_video_suffix(raw), delete=False) as src:
            src.write(raw)
            src_path = src.name
        out_path = src_path + '.jpg'
        for stamp in stamps:
            result = subprocess.run(
                ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
                 '-ss', stamp, '-i', src_path, '-frames:v', '1', '-q:v', '2', out_path],
                capture_output=True, timeout=20,
            )
            if result.returncode == 0 and Path(out_path).is_file() and Path(out_path).stat().st_size:
                return Path(out_path).read_bytes()
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        for path in (src_path, out_path):
            if path:
                Path(path).unlink(missing_ok=True)
    return None


def _first_frame(raw: bytes) -> bytes | None:
    return _extract_frame(raw, ('0',))


def _video_frame(raw: bytes) -> bytes | None:
    return _extract_frame(raw, ('0.5', '0'))


def normalize_portrait(raw: bytes) -> bytes:
    try:
        return _still_to_jpeg(raw)
    except OSError:
        frame = _video_frame(raw)
        if not frame:
            raise
        return _still_to_jpeg(frame)


def resample(audio: np.ndarray, source: int, target: int) -> np.ndarray:
    if source == target:
        return audio
    divisor = math.gcd(source, target)
    return resample_poly(audio, target // divisor, source // divisor).astype(np.float32)


def speed_audio(audio: np.ndarray, speed: float) -> np.ndarray:
    """Change playback duration by rate-resampling (pitch shifts with speed)."""
    if speed == 1.0:
        return audio
    ratio = Fraction(speed).limit_denominator(1000)
    return resample_poly(audio, ratio.denominator, ratio.numerator).astype(np.float32)


class SpeechResampler:
    """Use a continuous polyphase filter for both rate conversion and pitch-shifting speed."""

    def __init__(self, source: int, target: int, speed: float):
        if source <= 0 or target <= 0:
            raise SetupError('语音采样率无效。')
        self.source = source
        self.rate = max(1, round(source * speed))
        self.target = target
        self.convert = (None if self.rate == target else
                        av.AudioResampler(format='flt', layout='mono', rate=target))
        self.samples = self.emitted = 0

    def push(self, samples: np.ndarray) -> np.ndarray:
        if self.convert is None:
            return samples
        self.samples += len(samples)
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples[None], dtype=np.float32),
                                           format='flt', layout='mono')
        frame.sample_rate = self.rate
        result = self.convert.resample(frame)
        audio = (np.concatenate([f.to_ndarray()[0] for f in result]) if result
                 else np.empty(0, dtype=np.float32))
        self.emitted += len(audio)
        return audio

    def finish(self) -> np.ndarray:
        if self.convert is None:
            return np.empty(0, dtype=np.float32)
        # Supply right-hand filter context even for a final fragment shorter than the filter.
        total = (self.samples * self.target + self.rate - 1) // self.rate
        remaining = max(0, total - self.emitted)
        return self.push(np.zeros(128 + math.ceil(64 * self.rate / self.target), np.float32))[:remaining]


def _read_exact(stream, size: int) -> bytes:
    chunks = []
    remaining = size
    while remaining:
        piece = stream.read(remaining)
        if not piece:
            raise SetupError('Qwen3-TTS 流式响应中断。')
        chunks.append(piece)
        remaining -= len(piece)
    return b''.join(chunks)


class LocalQwen:
    def __init__(self):
        self.url = os.environ.get('AVATAR_TTS_URL', 'http://127.0.0.1:8021').rstrip('/')

    async def astream(self, client: aiohttp.ClientSession, script: SpeechRequest, text: str):
        # Cancelling the consumer closes the HTTP response, including while awaiting the first PCM.
        body = SpeechRequest(text=text, speaker=script.speaker, language=script.language)
        try:
            async with client.post(self.url + '/synthesize', json=body.model_dump(exclude={'speed'})) as resp:
                if resp.status != 200:
                    raise SetupError(f'Qwen3-TTS 合成失败（HTTP {resp.status}）。')
                read = resp.content.readexactly
                rate = struct.unpack('<I', await read(4))[0]
                if not 8000 <= rate <= 192000:
                    raise SetupError('Qwen3-TTS 返回了无效采样率。')
                while True:
                    count = struct.unpack('<I', await read(4))[0]
                    if not count:
                        return
                    if count > 16 * 1024 * 1024:
                        raise SetupError('Qwen3-TTS 返回的语音分段过长。')
                    samples = np.frombuffer(await read(count * 2), dtype='<i2')
                    yield samples.astype(np.float32) / 32768, rate
        except (aiohttp.ClientError, EOFError, TimeoutError) as exc:
            raise SetupError('Qwen3-TTS 流中断或响应超时。') from exc

    def stream(self, script: SpeechRequest, text: str) -> Iterator[tuple[np.ndarray, int]]:
        body = SpeechRequest(text=text, speaker=script.speaker, language=script.language)
        # Keep speed off the TTS wire so an older worker (extra=forbid) still accepts the body.
        request = Request(self.url + '/synthesize', data=body.model_dump_json(exclude={'speed'}).encode('utf-8'),
                          headers={'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=180) as response:
                rate = struct.unpack('<I', _read_exact(response, 4))[0]
                if rate <= 0:
                    raise SetupError('Qwen3-TTS 返回了无效采样率。')
                while True:
                    count = struct.unpack('<I', _read_exact(response, 4))[0]
                    if count == 0:
                        return
                    if count > 16 * 1024 * 1024:
                        raise SetupError('Qwen3-TTS 返回的语音分段过长。')
                    samples = np.frombuffer(_read_exact(response, count * 2), dtype='<i2')
                    yield samples.astype(np.float32) / 32768, rate
        except HTTPError as exc:
            raise SetupError(f'Qwen3-TTS 合成失败（HTTP {exc.code}），请查看 TTS 服务日志。') from exc
        except (URLError, TimeoutError) as exc:
            raise SetupError('Qwen3-TTS 服务不可用或响应超时，请检查 TTS 服务。') from exc

    def synthesize(self, script: SpeechRequest, text: str) -> tuple[np.ndarray, int]:
        chunks = []
        rate = 0
        for audio, sr in self.stream(script, text):
            chunks.append(audio)
            rate = sr
        if not chunks:
            raise SetupError('Qwen3-TTS 返回了无效语音。')
        return np.concatenate(chunks), rate


class FlashHead:
    def __init__(self):
        self.upstream = Path(os.environ.get('FLASHHEAD_DIR', UPSTREAM_DEFAULT)).resolve()
        self.checkpoints = Path(os.environ.get('FLASHHEAD_CKPT', ROOT / 'models' / 'SoulX-FlashHead-1_3B')).resolve()
        self.wav2vec = Path(os.environ.get('FLASHHEAD_WAV2VEC', ROOT / 'models' / 'wav2vec2-base-960h')).resolve()
        self.default_portrait = Path(os.environ.get('FLASHHEAD_PORTRAIT', self.upstream / 'examples' / 'girl.png')).resolve()
        self.api = None

    def load(self) -> VideoSpec:
        if self.api is None:
            if Path.cwd().resolve() != self.upstream or not (self.upstream / 'flash_head/configs/infer_params.yaml').is_file():
                raise SetupError('请通过 scripts/run-avatar.sh 从 SoulX-FlashHead 仓库目录启动服务。')
            if not self.checkpoints.is_dir() or not self.wav2vec.is_dir():
                raise SetupError('缺少 FlashHead 或 wav2vec2 权重目录，请按 README 下载。')

            import torch

            if not torch.cuda.is_available():
                raise SetupError('FlashHead 需要可用的 NVIDIA CUDA 环境。')

            from flash_head import inference

            pipeline = inference.get_pipeline(world_size=1, ckpt_dir=str(self.checkpoints),
                                              wav2vec_dir=str(self.wav2vec), model_type='lite')
            params = inference.get_infer_params()
            spec = VideoSpec(params['sample_rate'], params['tgt_fps'],
                             params['frame_num'] - params['motion_frames_num'])
            if spec.chunk_samples <= 0 or params['cached_audio_duration'] * spec.fps < params['frame_num']:
                raise SetupError('FlashHead 的音频窗口配置无效。')
            self.pipeline, self.params, self.spec = pipeline, params, spec
            self.torch, self.api = torch, inference
        return self.spec

    def warmup(self) -> VideoSpec:
        spec = self.load()
        portrait = self.default_portrait
        if not portrait.is_file():
            portrait = self.upstream / 'examples' / 'girl.png'
        if portrait.is_file():
            self.start(portrait)
            self.render(np.zeros(spec.chunk_samples, dtype=np.float32), spec.frames_per_chunk)
        return spec

    def start(self, portrait: Path | None) -> None:
        portrait = portrait or self.default_portrait
        if not portrait.is_file():
            raise SetupError('缺少参考头像，请上传图片或配置 FLASHHEAD_PORTRAIT。')
        with self.torch.no_grad():
            self.api.get_base_data(self.pipeline, cond_image_path_or_dir=str(portrait),
                                   base_seed=42, use_face_crop=False)
        history_samples = self.spec.sample_rate * self.params['cached_audio_duration']
        self.history = np.zeros(history_samples, dtype=np.float32)

    def render(self, audio: np.ndarray, frame_count: int) -> np.ndarray:
        history = self.history
        history[:-len(audio)] = history[len(audio):]
        history[-len(audio):] = audio
        end = self.params['cached_audio_duration'] * self.spec.fps
        start = end - self.params['frame_num']
        motion = self.params['motion_frames_num']
        with self.torch.no_grad():
            features = self.api.get_audio_embedding(self.pipeline, history, start, end)
            frames = self.api.run_pipeline(self.pipeline, features)
            frames = frames[motion:motion + frame_count].to(device='cpu', dtype=self.torch.uint8).numpy()
        if len(frames) != frame_count:
            raise SetupError('FlashHead 返回了意外的视频帧数。')
        return frames


def demo_portrait(level: float = 0) -> Image.Image:
    image = Image.new('RGB', (360, 360), '#18262d')
    draw = ImageDraw.Draw(image)
    draw.ellipse((48, 33, 312, 298), fill='#263d44')
    draw.ellipse((60, 46, 300, 286), outline='#44605d', width=2)
    draw.rounded_rectangle((63, 267, 297, 414), radius=56, fill='#98b3a5')
    draw.polygon(((124, 286), (180, 356), (237, 286)), fill='#d9e4cd')
    draw.rounded_rectangle((151, 223, 209, 306), radius=20, fill='#bf7966')
    draw.ellipse((101, 68, 259, 243), fill='#251f2b')
    draw.rounded_rectangle((113, 103, 247, 263), radius=62, fill='#d9947b')
    draw.ellipse((108, 73, 253, 162), fill='#251f2b')
    draw.ellipse((157, 99, 250, 151), fill='#d9947b')
    draw.ellipse((107, 147, 132, 208), fill='#251f2b')
    draw.ellipse((231, 146, 253, 206), fill='#251f2b')
    for x in (147, 208):
        draw.rounded_rectangle((x - 7, 167, x + 7, 170), radius=2, fill='#75473e')
        draw.ellipse((x - 4, 179, x + 4, 190), fill='#271e2c')
    draw.line((180, 185, 176, 207, 182, 207), fill='#a66054', width=2)
    draw.ellipse((164, 226 - 8 * level, 196, 230 + 12 * level), fill='#814b51')
    draw.ellipse((119, 203, 125, 210), fill='#ecce93')
    draw.ellipse((236, 203, 242, 210), fill='#ecce93')
    return image


class DemoEngine:
    spec = VideoSpec(16000, 25, 16)

    def load(self) -> VideoSpec:
        return self.spec

    def start(self, portrait: Path | None) -> None:
        self.portrait = None
        if portrait:
            with Image.open(portrait) as image:
                self.portrait = np.asarray(ImageOps.fit(image.convert('RGB'), (360, 360)))

    def synthesize(self, script: SpeechRequest, text: str) -> tuple[np.ndarray, int]:
        rate = self.spec.sample_rate
        duration = min(8, max(.65, len(text) * .075))
        clock = np.arange(round(duration * rate), dtype=np.float32) / rate
        envelope = np.sin(2 * np.pi * 2.4 * clock) ** 4
        audio = .12 * np.sin(2 * np.pi * 235 * clock) * envelope
        return audio.astype(np.float32), rate

    def stream(self, script: SpeechRequest, text: str) -> Iterator[tuple[np.ndarray, int]]:
        yield self.synthesize(script, text)

    def render(self, audio: np.ndarray, frame_count: int) -> np.ndarray:
        if self.portrait is not None:
            return np.broadcast_to(self.portrait, (frame_count, *self.portrait.shape))
        blocks = audio.reshape(self.spec.frames_per_chunk, -1)[:frame_count]
        levels = np.abs(blocks).mean(axis=1)
        return np.stack([np.asarray(demo_portrait(min(1.0, level * 14))) for level in levels])
