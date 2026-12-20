import json
import os
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image

from .composite import extract_loop, validate_crop, write_head
from .engine import ROOT, _first_frame, _still_to_jpeg
from .protocol import MAX_CHARACTERS, MAX_NAME, MAX_PORTRAIT, MAX_VIDEO

VIDEO_SUFFIXES = {'.mp4', '.webm', '.mov', '.m4v'}


def catalog_root() -> Path:
    return Path(os.environ.get('AVATAR_CHARACTER_ROOT', ROOT / 'data' / 'characters'))


@dataclass(frozen=True)
class Character:
    id: str
    name: str
    idle_name: str
    work_name: str
    portrait_name: str = 'portrait.jpg'
    crop: dict | None = None

    def directory(self, root: Path) -> Path:
        return root / self.id


class CharacterCatalog:
    def __init__(self, root: Path):
        self._cache_locks = {}
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def list(self) -> list[Character]:
        characters = [self._read(path) for path in self.root.iterdir() if path.is_dir() and (path / 'meta.json').is_file()]
        characters.sort(key=lambda item: (item.name, item.id))
        return characters

    def get(self, character_id: str) -> Character:
        meta = self.root / character_id / 'meta.json'
        if not meta.is_file():
            raise ValueError('找不到该形象。')
        return self._read(meta.parent)

    def path(self, character: Character, kind: Literal['idle', 'work', 'portrait', 'head']) -> Path:
        name = {
            'idle': character.idle_name,
            'work': character.work_name,
            'portrait': character.portrait_name,
            'head': 'head.jpg',
        }[kind]
        return character.directory(self.root) / name

    def create(self, name: str, idle: bytes, idle_name: str, work: bytes, work_name: str) -> Character:
        name = self._name(name)
        idle_file = self._video_name('idle', idle, idle_name)
        work_file = self._video_name('work', work, work_name)
        if not idle or not work:
            raise ValueError('请上传未工作的静态视频和工作时的动态视频。')
        if len(self.list()) >= MAX_CHARACTERS:
            raise ValueError('形象数量已达上限。')
        still = self._extract_still(work)
        character = Character(id=uuid.uuid4().hex, name=name, idle_name=idle_file, work_name=work_file)
        staging = Path(tempfile.mkdtemp(prefix='new-', dir=self.root))
        try:
            self._write(staging, character, idle, work, still)
            os.replace(staging, character.directory(self.root))
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return character

    def update(self, character_id: str, name: str | None = None, idle: tuple[bytes, str] | None = None,
               work: tuple[bytes, str] | None = None) -> Character:
        character = self.get(character_id)
        directory = character.directory(self.root)
        next_name = self._name(name) if name is not None else character.name
        idle_bytes = idle_file = None
        work_bytes = work_file = None
        still = None
        if idle is not None:
            idle_bytes, idle_given = idle
            idle_file = self._video_name('idle', idle_bytes, idle_given)
        if work is not None:
            work_bytes, work_given = work
            work_file = self._video_name('work', work_bytes, work_given)
            still = self._extract_still(work_bytes)
        updated = Character(
            id=character.id,
            name=next_name,
            idle_name=idle_file or character.idle_name,
            work_name=work_file or character.work_name,
            portrait_name=character.portrait_name,
            crop=None if work_bytes is not None else character.crop,
        )
        if idle_bytes is not None:
            self._replace_file(directory / character.idle_name, directory / updated.idle_name, idle_bytes)
            (directory / 'idle.npy').unlink(missing_ok=True)
        if work_bytes is not None:
            self._replace_file(directory / character.work_name, directory / updated.work_name, work_bytes)
            (directory / updated.portrait_name).write_bytes(still)
            head = directory / 'head.jpg'
            head.unlink(missing_ok=True)
            (directory / 'body.npy').unlink(missing_ok=True)
        (directory / 'meta.json').write_text(self._meta(updated), encoding='utf-8')
        return updated

    def set_crop(self, character_id: str, x, y, size) -> Character:
        character = self.get(character_id)
        canvas = self.path(character, 'portrait')
        with Image.open(canvas) as image:
            crop = validate_crop(image.width, image.height, x, y, size)
        write_head(canvas, crop, self.path(character, 'head'))
        updated = Character(
            id=character.id,
            name=character.name,
            idle_name=character.idle_name,
            work_name=character.work_name,
            portrait_name=character.portrait_name,
            crop=crop,
        )
        (character.directory(self.root) / 'meta.json').write_text(self._meta(updated), encoding='utf-8')
        return updated

    def load_loop(self, character: Character, fps: int, kind: Literal['idle', 'work'] = 'work') -> np.ndarray:
        portrait = self.path(character, 'portrait')
        with Image.open(portrait) as image:
            width, height = image.size
            still = np.array(image.convert('RGB'))
        dest = character.directory(self.root) / ('idle.npy' if kind == 'idle' else 'body.npy')
        source = self.path(character, kind)
        stamp = dest.with_suffix('.cache.json')
        lock = self._cache_locks.setdefault(dest, threading.Lock())
        with lock:
            stat = source.stat()
            version = [2, fps, stat.st_mtime_ns, stat.st_size]
            try:
                if json.loads(stamp.read_text(encoding='utf-8')) == version:
                    cached = self._read_loop(dest, height, width)
                    if cached is not None:
                        return cached
            except (OSError, ValueError):
                pass
            tmp = dest.with_name(f'{dest.stem}-{uuid.uuid4().hex}.tmp.npy')
            try:
                frames = extract_loop(source, width, height, fps, dest=tmp)
                if frames is None or not len(frames):
                    return still[None, ...]
                if not isinstance(frames, np.memmap):
                    np.save(tmp, frames)
                del frames  # close the mapped temp file before renaming on Windows
                tmp.replace(dest)
                stamp.write_text(json.dumps(version), encoding='utf-8')
            finally:
                tmp.unlink(missing_ok=True)
            loaded = self._read_loop(dest, height, width)
            return still[None, ...] if loaded is None else loaded

    def load_idle(self, character: Character, fps: int) -> np.ndarray:
        return self.load_loop(character, fps, kind='idle')

    def _read_loop(self, dest: Path, height: int, width: int) -> np.ndarray | None:
        if not dest.is_file():
            return None
        try:
            frames = np.load(dest, mmap_mode='r')
        except (OSError, ValueError):
            return None
        if (frames.ndim == 4 and frames.shape[1] == height and frames.shape[2] == width
                and frames.dtype == np.uint8 and len(frames) > 0):
            return frames
        return None

    def delete(self, character_id: str) -> None:
        character = self.get(character_id)
        shutil.rmtree(character.directory(self.root))

    def _read(self, directory: Path) -> Character:
        data = json.loads((directory / 'meta.json').read_text(encoding='utf-8'))
        crop = data.get('crop')
        if not isinstance(crop, dict):
            crop = None
        return Character(
            id=directory.name,
            name=data['name'],
            idle_name=data['idle'],
            work_name=data['work'],
            portrait_name=data.get('portrait', 'portrait.jpg'),
            crop=crop,
        )

    def _write(self, directory: Path, character: Character, idle: bytes, work: bytes, still: bytes) -> None:
        (directory / character.idle_name).write_bytes(idle)
        (directory / character.work_name).write_bytes(work)
        (directory / character.portrait_name).write_bytes(still)
        (directory / 'meta.json').write_text(self._meta(character), encoding='utf-8')

    def _meta(self, character: Character) -> str:
        payload = {
            'name': character.name,
            'idle': character.idle_name,
            'work': character.work_name,
            'portrait': character.portrait_name,
            'crop': character.crop,
        }
        return json.dumps(payload, ensure_ascii=False)

    def _extract_still(self, work: bytes) -> bytes:
        frame = _first_frame(work)
        if not frame:
            raise ValueError('无法从动态视频读取起始帧，请换一段可播放的视频。')
        return self._still(frame)

    def _still(self, raw: bytes) -> bytes:
        if not raw:
            raise ValueError('无法从动态视频读取起始帧，请换一段可播放的视频。')
        if len(raw) > MAX_PORTRAIT:
            raise ValueError('起始帧须为 JPG、PNG 或 WebP，最大 5 MB。')
        try:
            return _still_to_jpeg(raw)
        except OSError as exc:
            raise ValueError('无法从动态视频读取起始帧，请换一段可播放的视频。') from exc

    def _name(self, name: str) -> str:
        name = (name or '').strip()
        if not name:
            raise ValueError('请填写形象名称。')
        if len(name) > MAX_NAME:
            raise ValueError('形象名称最多 40 个字符。')
        return name

    def _video_name(self, stem: str, payload: bytes, filename: str) -> str:
        suffix = Path(filename or '').suffix.lower()
        if suffix not in VIDEO_SUFFIXES or not payload or len(payload) > MAX_VIDEO:
            raise ValueError('视频须为 MP4、WebM 或 MOV，最大 80 MB。')
        return f'{stem}{suffix}'

    def _replace_file(self, previous: Path, current: Path, payload: bytes) -> None:
        current.write_bytes(payload)
        if previous != current and previous.is_file():
            previous.unlink()
