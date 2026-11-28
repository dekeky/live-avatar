import asyncio
import logging
import os
import struct
import threading
import time
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

from .protocol import LANGUAGES, SPEAKERS, SpeechRequest

logger = logging.getLogger('uvicorn.error').getChild(__name__)
lock = threading.Lock()


def chunk_size() -> int:
    return max(1, int(os.environ.get('QWEN_TTS_CHUNK_SIZE', '8')))


def load_model():
    import torch
    from faster_qwen3_tts import FasterQwen3TTS

    device = os.environ.get('QWEN_TTS_DEVICE', 'cuda:0')
    if device == 'cpu':
        dtype = torch.float32
        mapped = 'cpu'
    else:
        with torch.cuda.device(torch.device(device)):
            dtype = torch.bfloat16 if torch.cuda.is_bf16_supported(including_emulation=False) else torch.float16
        mapped = device
    return FasterQwen3TTS.from_pretrained(
        os.environ.get('QWEN_TTS_MODEL', 'Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice'),
        backend='torch',
        device=mapped,
        dtype=dtype,
    )


def pcm_frames(model, request: SpeechRequest):
    first = True
    started = time.perf_counter()
    samples = 0
    rate = 0
    for audio, sr, _timing in model.generate_custom_voice_streaming(
        text=request.text,
        speaker=request.speaker,
        language=request.language,
        chunk_size=chunk_size(),
    ):
        pcm = np.asarray(audio, dtype=np.float32).reshape(-1)
        if not len(pcm) or not np.isfinite(pcm).all():
            continue
        if first:
            rate = int(sr)
            if rate <= 0:
                raise ValueError('No valid speech generated')
            logger.info('TTS first chunk %.0fms (%d chars)', (time.perf_counter() - started) * 1000, len(request.text))
            yield struct.pack('<I', rate)
            first = False
        packed = (np.clip(pcm, -1, 1) * 32767).astype('<i2')
        samples += len(packed)
        yield struct.pack('<I', len(packed)) + packed.tobytes()
    if first:
        raise ValueError('No valid speech generated')
    yield struct.pack('<I', 0)
    elapsed = time.perf_counter() - started
    duration = samples / rate
    logger.info('TTS synthesis %.2fs for %.2fs of audio (RTF %.2f, %d chars)',
                elapsed, duration, elapsed / duration if duration else 0, len(request.text))


def warm_model():
    start = time.perf_counter()
    model = load_model()
    loaded = time.perf_counter()
    model.warmup(prefill_len=100)
    for _ in pcm_frames(model, SpeechRequest(text='你好，欢迎收听。', speaker='Vivian', language='Chinese')):
        pass
    logger.info('Qwen3-TTS ready, load %.2fs, warmup %.2fs', loaded - start, time.perf_counter() - loaded)
    return model


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.model = await asyncio.to_thread(warm_model)
    try:
        yield
    finally:
        del app.state.model


app = FastAPI(title='Qwen3-TTS worker', lifespan=lifespan)


@app.get('/health')
def health():
    if not hasattr(app.state, 'model'):
        raise HTTPException(503, 'Model is not ready')
    return {'ok': True, 'modelLoaded': True}


@app.post('/synthesize')
def synthesize(request: SpeechRequest):
    if request.speaker not in SPEAKERS or request.language not in LANGUAGES:
        raise HTTPException(422, 'Unsupported speaker or language')

    def generate():
        with lock:
            try:
                yield from pcm_frames(app.state.model, request)
            except ValueError:
                logger.exception('Qwen3-TTS generation failed')
                raise

    return StreamingResponse(generate(), media_type='application/octet-stream')
