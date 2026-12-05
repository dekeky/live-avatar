import asyncio
import json
import logging
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from aiortc import RTCSessionDescription
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from .characters import Character, CharacterCatalog, catalog_root
from .composite import paste_heads, still_loop
from .desktop import router as desktop_router, streams as desktop_streams
from .engine import ROOT, DemoEngine, FlashHead, LocalQwen, SetupError, VideoSpec, demo_portrait, jpeg, resample
from .protocol import LANGUAGES, MAX_CHARACTERS, MAX_NAME, MAX_PORTRAIT, MAX_TEXT, MAX_VIDEO, SPEAKERS, CropRequest, SessionOffer, SpeakCommand, SpeechRequest, split_script
from .rtc import AvatarTrack, RtcMedia, advertise_sdp, create_peer

logger = logging.getLogger('uvicorn.error').getChild(__name__)
STATIC = ROOT / 'web'


def media_halted(media: RtcMedia, live: bool = False) -> bool:
    return media.stopped.is_set() or (live and media.speech_stop.is_set())


async def report_playback(socket: WebSocket, media: RtcMedia):
    try:
        while not media.stopped.is_set():
            await socket.send_json(await media.updates.get())
    except (RuntimeError, WebSocketDisconnect, OSError):
        media.stop()


class Studio:
    def __init__(self):
        mode = os.environ.get('AVATAR_MODE', 'flashhead')
        self.demo = mode == 'demo'
        self.voice_only = mode == 'voice'
        self.video = DemoEngine() if self.demo else FlashHead()
        self.tts = self.video if self.demo else LocalQwen()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='flashhead')
        self.lock = asyncio.Lock()

    async def run_video(self, function, *args):
        return await asyncio.get_running_loop().run_in_executor(self.executor, partial(function, *args))

    async def iter_speech(self, request: SpeechRequest, text: str):
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()

        def produce():
            try:
                for chunk in self.tts.stream(request, text):
                    asyncio.run_coroutine_threadsafe(queue.put(chunk), loop).result()
                asyncio.run_coroutine_threadsafe(queue.put(None), loop).result()
            except Exception as exc:
                asyncio.run_coroutine_threadsafe(queue.put(exc), loop).result()

        worker = asyncio.create_task(asyncio.to_thread(produce))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            await worker

    async def begin_preview(self, socket: WebSocket, media: RtcMedia, idle_ready=None):
        media.configure(self.spec)
        idle = await idle_ready if idle_ready is not None else default_idle_frames(self)
        media.use_idle(idle)
        media.start_idle()
        await socket.send_json({'type': 'meta', 'fps': self.spec.fps, 'sampleRate': self.spec.sample_rate})
        await socket.send_json({'type': 'status', 'stage': 'preview'})

    async def speak(self, socket: WebSocket, request: SpeechRequest, portrait: Path | None, media: RtcMedia,
                    paste=None, portrait_ready=None, loop_ready=None):
        sections = split_script(request.text)
        spec = self.spec
        if media.stopped.is_set():
            return
        media.speech_stop.clear()
        media.spoken = 0
        media.live_samples = 0
        await socket.send_json({'type': 'status', 'stage': 'synthesizing'})
        buffer = np.empty(0, dtype=np.float32)
        started = False
        spliced = False
        splice_task = None
        first_audio = time.perf_counter()
        body = None
        cursor = 0
        if loop_ready is None and paste is not None:
            loader, _x, _y, _size = paste
            loop_ready = asyncio.create_task(asyncio.to_thread(loader))
        if portrait_ready is None and not self.voice_only:
            portrait_ready = asyncio.create_task(self.run_video(self.video.start, portrait))

        async def render_chunk(samples: np.ndarray) -> bool:
            nonlocal body, cursor, spliced, splice_task
            if not spliced:
                splice_task = asyncio.create_task(media.splice_to_live())
                spliced = True
            elif not await media.wait_for_generate_space():
                return False
            count = math.ceil(len(samples) * spec.fps / spec.sample_rate)
            if self.voice_only:
                if body is None:
                    body = await loop_ready if loop_ready is not None else media.idle_frames
                frames = body[(cursor + np.arange(count)) % len(body)]
            else:
                padded = np.pad(samples, (0, spec.chunk_samples - len(samples)))
                begin = time.perf_counter()
                frames = await self.run_video(self.video.render, padded, count)
                if paste is not None:
                    _loader, x, y, size = paste
                    if body is None:
                        body = await loop_ready
                    frames = paste_heads(body, frames, x, y, size, start=cursor)
                elapsed = time.perf_counter() - begin
                if count == spec.frames_per_chunk and elapsed > count / spec.fps:
                    logger.info('Video render %.2fs for %.2fs of video', elapsed, count / spec.fps)
            cursor += len(frames)
            if media_halted(media, live=True):
                return False
            media.put(samples, frames)
            return True

        async def pump(text: str) -> bool:
            nonlocal buffer, started
            async for audio, rate in self.iter_speech(request, text):
                if media_halted(media, live=True):
                    return False
                if not len(audio) or rate <= 0 or not np.isfinite(audio).all():
                    raise SetupError('Qwen3-TTS 返回了无效语音。')
                if not started:
                    if portrait_ready is not None:
                        await portrait_ready
                    if loop_ready is not None:
                        await loop_ready
                    await socket.send_json({'type': 'status', 'stage': 'generating'})
                    logger.info('First audio after %.2fs (start+loop overlapped with ICE)', time.perf_counter() - first_audio)
                    started = True
                buffer = np.concatenate((buffer, resample(audio, rate, spec.sample_rate)))
                while len(buffer) >= spec.chunk_samples:
                    if not await render_chunk(buffer[:spec.chunk_samples]):
                        return False
                    buffer = buffer[spec.chunk_samples:]
            return not media_halted(media, live=True)

        try:
            for text in sections:
                if not await pump(text):
                    return
            if portrait_ready is not None:
                await portrait_ready
            if loop_ready is not None:
                await loop_ready
            if len(buffer) and not await render_chunk(buffer):
                return
            if splice_task is not None:
                await splice_task
            if media.speech_stop.is_set():
                return
            if not media.live_samples:
                raise SetupError('没有可播放的音视频。')
            live_end = media.end
            media.resume_idle()
            await media.wait_played(live_end)
            if not media.stopped.is_set() and not media.speech_stop.is_set():
                await socket.send_json({'type': 'done', 'seconds': media.live_samples / media.rate})
                await socket.send_json({'type': 'status', 'stage': 'preview'})
        finally:
            if splice_task is not None and not splice_task.done():
                with suppress(Exception):
                    await splice_task
            media.resume_idle()
            if not media.stopped.is_set():
                with suppress(RuntimeError, WebSocketDisconnect):
                    await socket.send_json({'type': 'status', 'stage': 'preview'})
            for task in (portrait_ready, loop_ready):
                if task is not None and not task.done():
                    task.cancel()
                if task is not None:
                    with suppress(Exception):
                        await task


@asynccontextmanager
async def lifespan(app: FastAPI):
    studio = Studio()
    try:
        start = time.perf_counter()
        if studio.voice_only:
            studio.spec = VideoSpec(16000, 25, 16)
            logger.info('Voice-only mode uses the uploaded video during speech')
        else:
            studio.spec = await studio.run_video(studio.video.load if studio.demo else studio.video.warmup)
        logger.info('Video engine ready in %.2fs', time.perf_counter() - start)
        app.state.studio = studio
        app.state.catalog = CharacterCatalog(catalog_root())
        yield
    finally:
        studio.executor.shutdown(cancel_futures=True)


def default_idle_frames(studio: Studio) -> np.ndarray:
    if studio.demo:
        return still_loop(demo_portrait(), 360, 360)
    path = studio.video.default_portrait
    if path.is_file():
        return still_loop(path, 512, 512)
    return still_loop(demo_portrait(), 512, 512)


app = FastAPI(title='数字人口播台', lifespan=lifespan)
app.mount('/static', StaticFiles(directory=STATIC), name='static')
app.include_router(desktop_router)


def html_page(name: str):
    return FileResponse(STATIC / name, headers={'Cache-Control': 'no-cache, must-revalidate'})


@app.middleware('http')
async def no_cache_assets(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path in ('/', '/characters') or path.startswith('/static/') or path.startswith('/characters/'):
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response


@app.get('/')
def index():
    return html_page('index.html')


@app.get('/characters')
def characters_page():
    return html_page('characters.html')


@app.get('/characters/new')
def character_new_page():
    return html_page('character-edit.html')


@app.get('/characters/{character_id}/edit')
def character_edit_page(character_id: str):
    return html_page('character-edit.html')


def catalog_http(exc: ValueError) -> HTTPException:
    status = 404 if str(exc) == '找不到该形象。' else 400
    return HTTPException(status_code=status, detail=str(exc))


def character_json(character: Character) -> dict:
    base = f'/api/characters/{character.id}'
    return {'id': character.id, 'name': character.name, 'crop': character.crop,
            'idleUrl': f'{base}/idle', 'workUrl': f'{base}/work',
            'portraitUrl': f'{base}/portrait', 'headUrl': f'{base}/head'}


async def maybe_upload(upload: UploadFile | None) -> tuple[bytes, str] | None:
    if upload is None or not upload.filename:
        return None
    data = await upload.read()
    if not data:
        return None
    return data, upload.filename


@app.get('/api/characters')
def list_characters():
    return {'characters': [character_json(item) for item in app.state.catalog.list()]}


@app.post('/api/characters')
async def create_character(name: str = Form(...), idle: UploadFile = File(...), work: UploadFile = File(...)):
    try:
        character = app.state.catalog.create(
            name, await idle.read(), idle.filename or '', await work.read(), work.filename or '')
    except ValueError as exc:
        raise catalog_http(exc) from exc
    return character_json(character)


@app.patch('/api/characters/{character_id}')
async def update_character(character_id: str, name: str | None = Form(None),
                           idle: UploadFile | None = File(None), work: UploadFile | None = File(None)):
    try:
        character = app.state.catalog.update(
            character_id, name=name, idle=await maybe_upload(idle), work=await maybe_upload(work))
    except ValueError as exc:
        raise catalog_http(exc) from exc
    return character_json(character)


@app.put('/api/characters/{character_id}/crop')
def set_character_crop(character_id: str, body: CropRequest):
    try:
        character = app.state.catalog.set_crop(character_id, body.x, body.y, body.size)
    except ValueError as exc:
        raise catalog_http(exc) from exc
    return character_json(character)


@app.delete('/api/characters/{character_id}', status_code=204)
def delete_character(character_id: str):
    try:
        app.state.catalog.delete(character_id)
    except ValueError as exc:
        raise catalog_http(exc) from exc


@app.get('/api/characters/{character_id}/{kind}')
def character_file(character_id: str, kind: str):
    if kind not in ('idle', 'work', 'portrait', 'head'):
        raise HTTPException(status_code=404, detail='找不到该形象。')
    try:
        character = app.state.catalog.get(character_id)
        path = app.state.catalog.path(character, kind)
    except ValueError as exc:
        raise catalog_http(exc) from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail='找不到该形象。')
    return FileResponse(path)


@app.get('/api/config')
def configuration():
    return {'demo': app.state.studio.demo, 'voiceOnly': app.state.studio.voice_only, 'desktopOverlay': True,
            'speakers': SPEAKERS, 'languages': LANGUAGES,
            'maxText': MAX_TEXT, 'maxPortrait': MAX_PORTRAIT, 'maxVideo': MAX_VIDEO,
            'maxCharacters': MAX_CHARACTERS, 'maxName': MAX_NAME}


@app.get('/api/portrait')
def default_portrait():
    studio = app.state.studio
    if studio.demo:
        return Response(jpeg(demo_portrait()), media_type='image/jpeg')
    path = studio.video.default_portrait
    if not path.is_file():
        return Response(status_code=404)
    return FileResponse(path)


def session_assets(studio: Studio, character_id: str | None):
    catalog = app.state.catalog
    portrait = None
    paste = None
    loop_ready = None
    if character_id:
        chosen = catalog.get(character_id)
        fps = studio.spec.fps
        idle_ready = asyncio.create_task(asyncio.to_thread(catalog.load_idle, chosen, fps))
        if chosen.crop:
            head = catalog.path(chosen, 'head')
            if not head.is_file():
                chosen = catalog.set_crop(chosen.id, chosen.crop['x'], chosen.crop['y'], chosen.crop['size'])
                head = catalog.path(chosen, 'head')
            portrait = head

            def load_body():
                return catalog.load_loop(catalog.get(chosen.id), fps)

            paste = (load_body, chosen.crop['x'], chosen.crop['y'], chosen.crop['size'])
            loop_ready = asyncio.create_task(asyncio.to_thread(load_body))
        return chosen, portrait, paste, idle_ready, loop_ready
    idle_ready = asyncio.create_task(asyncio.to_thread(default_idle_frames, studio))
    return None, None, None, idle_ready, None


async def run_preview_session(socket: WebSocket):
    origin = socket.headers.get('origin')
    if origin and urlsplit(origin).netloc.lower() != socket.headers.get('host', '').lower():
        await socket.close(code=1008)
        return

    await socket.accept()
    studio = app.state.studio
    media = RtcMedia()
    connection_ready = asyncio.Event()
    reporter = peer = idle_ready = loop_ready = None
    desktop_token = None
    speaking = False
    try:
        request_data = await asyncio.wait_for(socket.receive_text(), 15)
        if len(request_data) > 60_000:
            raise ValueError('口播请求过长。')
        first = json.loads(request_data)
        if not isinstance(first, dict):
            raise ValueError('请求格式无效。')
        if first.get('type') == 'speak':
            raise ValueError('请先点击预览建立连接。')
        offer = SessionOffer.model_validate(first)
        character, portrait, paste, idle_ready, loop_ready = session_assets(studio, offer.character_id)
        desktop_token = offer.desktop_token
        if desktop_token is not None:
            feed = desktop_streams.bind(desktop_token, media)
            media.on_video = partial(feed.offer, media)
        peer = create_peer()

        @peer.on('connectionstatechange')
        def connection_changed():
            if peer.connectionState == 'connected':
                connection_ready.set()
            elif peer.connectionState in ('failed', 'closed'):
                media.stop()
                connection_ready.set()

        ice_begin = time.perf_counter()
        try:
            await peer.setRemoteDescription(RTCSessionDescription(sdp=offer.sdp, type='offer'))
            if sorted(track.kind for track in peer.getTransceivers()) != ['audio', 'video']:
                raise SetupError('WebRTC 请求需要一条音轨和一条视频轨。')
            peer.addTrack(AvatarTrack(media, 'audio'))
            peer.addTrack(AvatarTrack(media, 'video'))
            answer = await peer.createAnswer()
            await asyncio.wait_for(peer.setLocalDescription(answer), 15)
            if any(track.currentDirection != 'sendonly' for track in peer.getTransceivers()):
                raise SetupError('WebRTC 客户端必须能接收音频和视频。')
            logger.info('WebRTC answer in %.2fs gather=%s', time.perf_counter() - ice_begin, peer.iceGatheringState)
            await socket.send_json({'type': 'answer', 'sdp': advertise_sdp(peer.localDescription.sdp, socket.headers.get('host'))})
            await asyncio.wait_for(connection_ready.wait(), 8)
            logger.info('WebRTC %s ice=%s after %.2fs', peer.connectionState, peer.iceConnectionState,
                        time.perf_counter() - ice_begin)
        except asyncio.TimeoutError as exc:
            logger.warning('WebRTC timeout after %.2fs connection=%s ice=%s gather=%s',
                           time.perf_counter() - ice_begin, peer.connectionState, peer.iceConnectionState,
                           peer.iceGatheringState)
            raise SetupError('无法建立媒体直连，请重试。') from exc
        if media.stopped.is_set():
            if peer.connectionState == 'failed':
                raise SetupError('无法建立媒体直连，请重试。')
            return

        await studio.begin_preview(socket, media, idle_ready)
        idle_ready = None
        reporter = asyncio.create_task(report_playback(socket, media))

        while not media.stopped.is_set():
            message = await socket.receive_json()
            if not isinstance(message, dict):
                await send_error(socket, '请求格式无效。')
                continue
            kind = message.get('type')
            if kind == 'close':
                break
            if kind == 'cancel':
                media.cancel_speech()
                continue
            if kind != 'speak':
                await send_error(socket, '请求格式无效。')
                continue
            command = SpeakCommand.model_validate(message)
            request = command.request
            if request.speaker not in SPEAKERS or request.language not in LANGUAGES:
                await send_error(socket, '请选择支持的音色和语言。')
                continue
            if not split_script(request.text):
                await send_error(socket, '请输入要朗读的文稿。')
                continue
            if character is not None and not character.crop:
                await send_error(socket, '请先框选数字人头部。')
                continue
            if speaking or studio.lock.locked():
                await send_error(socket, '推理服务正在处理另一个任务，请稍后重试。')
                continue
            speaking = True
            try:
                async with studio.lock:
                    await studio.speak(socket, request, portrait, media, paste, None, loop_ready)
            except (ValueError, SetupError) as exc:
                await send_error(socket, str(exc))
                media.resume_idle()
            except Exception:
                logger.exception('Avatar inference failed')
                await send_error(socket, '推理失败，请查看服务端日志。')
                media.resume_idle()
            finally:
                speaking = False
    except WebSocketDisconnect:
        pass
    except json.JSONDecodeError:
        await send_error(socket, '请求格式无效。')
    except (ValidationError, KeyError):
        await send_error(socket, '请求格式无效。')
    except asyncio.TimeoutError:
        await send_error(socket, '接收预览请求超时，请重新开始。')
    except (ValueError, SetupError) as exc:
        await send_error(socket, str(exc))
    except Exception:
        logger.exception('Avatar session failed')
        await send_error(socket, '预览连接失败，请查看服务端日志。')
    finally:
        media.stop()
        if desktop_token is not None:
            desktop_streams.unbind(desktop_token, media)
        for task in (reporter, idle_ready, loop_ready):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
        if peer is not None:
            await peer.close()
        with suppress(RuntimeError, WebSocketDisconnect):
            await socket.close()


@app.websocket('/ws/session')
@app.websocket('/ws/agent-session')
async def session_socket(socket: WebSocket):
    await run_preview_session(socket)


@app.websocket('/ws/speak')
async def speak_socket(socket: WebSocket):
    await run_preview_session(socket)


async def send_error(socket: WebSocket, message: str):
    with suppress(RuntimeError, WebSocketDisconnect):
        await socket.send_json({'type': 'error', 'message': message})
