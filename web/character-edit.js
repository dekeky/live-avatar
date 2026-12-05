'use strict';

const byId = (id) => document.getElementById(id);
const form = byId('character-form');
const error = byId('error');
const nameInput = byId('character-name');
const idleInput = byId('idle-file');
const workInput = byId('work-file');
const idInput = byId('character-id');
const save = byId('save-character');
const cropPanel = byId('crop-panel');
const cropStage = byId('crop-stage');
const cropImage = byId('crop-image');
const cropBox = byId('crop-box');
const idlePreview = byId('idle-preview');
const workPreview = byId('work-preview');
const idleEmpty = byId('idle-empty');
const workEmpty = byId('work-empty');
const idlePickLabel = byId('idle-pick-label');
const workPickLabel = byId('work-pick-label');
const editorTitle = byId('editor-title');
const suffix = /\.(mp4|webm|mov|m4v)$/i;
const editMatch = location.pathname.match(/^\/characters\/([0-9a-f]+)\/edit\/?$/i);
let configuration;
let busy = false;
let cropValue = null;
let cropSource = null;
let drag = null;
let idleObjectUrl = null;
let workVideoUrl = null;
let workFrameUrl = null;
let pendingVideoCrop = false;

function showError(message = '') {
  error.textContent = message;
  error.hidden = !message;
}

function revoke(url) {
  if (url) URL.revokeObjectURL(url);
}

function mediaMetrics() {
  return {
    naturalWidth: cropImage.naturalWidth,
    naturalHeight: cropImage.naturalHeight,
    clientWidth: cropImage.clientWidth,
  };
}

function apiError(payload, fallback) {
  if (payload && typeof payload.detail === 'string') return payload.detail;
  return fallback;
}

function checkVideo(file, required) {
  if (!file) {
    if (required) throw new Error('请放入待机视频和口播视频。');
    return;
  }
  if (!suffix.test(file.name) || file.size > configuration.maxVideo || !file.size) {
    throw new Error('视频须为 MP4、WebM 或 MOV，最大 80 MB。');
  }
}

async function readJson(response) {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(apiError(payload, '请求失败，请重试。'));
  return payload;
}

function firstFrameFromFile(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const video = document.createElement('video');
    video.muted = true;
    video.playsInline = true;
    video.preload = 'auto';
    video.setAttribute('playsinline', '');
    video.style.cssText = 'position:fixed;left:-9999px;width:16px;height:16px';
    document.body.append(video);
    let settled = false;
    let capturing = false;
    const fail = () => {
      if (settled) return;
      settled = true;
      URL.revokeObjectURL(url);
      video.remove();
      reject(new Error('无法从这段视频读取起始帧，请换一段可播放的 MP4、WebM 或 MOV。'));
    };
    const capture = () => {
      if (settled || capturing) return;
      if (!video.videoWidth) {
        fail();
        return;
      }
      capturing = true;
      const canvas = document.createElement('canvas');
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext('2d').drawImage(video, 0, 0);
      canvas.toBlob((blob) => {
        URL.revokeObjectURL(url);
        video.remove();
        if (settled) return;
        settled = true;
        if (!blob) {
          reject(new Error('无法从这段视频读取起始帧，请换一段可播放的 MP4、WebM 或 MOV。'));
          return;
        }
        resolve(URL.createObjectURL(blob));
      }, 'image/jpeg', 0.92);
    };
    video.addEventListener('error', fail);
    video.addEventListener('loadeddata', () => {
      const stamp = video.duration && video.duration < 0.08 ? 0 : 0.001;
      video.addEventListener('seeked', capture, { once: true });
      try {
        video.currentTime = stamp;
      } catch {
        capture();
      }
      setTimeout(() => {
        if (!settled && video.videoWidth) capture();
        else if (!settled && !capturing) fail();
      }, 800);
    }, { once: true });
    video.src = url;
  });
}

function naturalPoint(event) {
  const media = mediaMetrics();
  const rect = cropImage.getBoundingClientRect();
  const x = (event.clientX - rect.left) * media.naturalWidth / rect.width;
  const y = (event.clientY - rect.top) * media.naturalHeight / rect.height;
  return {
    x: Math.max(0, Math.min(media.naturalWidth, x)),
    y: Math.max(0, Math.min(media.naturalHeight, y)),
  };
}

function clampSquare(x, y, size, width, height) {
  const metrics = width == null ? mediaMetrics() : { naturalWidth: width, naturalHeight: height };
  const maxW = metrics.naturalWidth;
  const maxH = metrics.naturalHeight;
  size = Math.max(64, Math.min(Math.round(size), maxW, maxH));
  x = Math.max(0, Math.min(Math.round(x), maxW - size));
  y = Math.max(0, Math.min(Math.round(y), maxH - size));
  return { x, y, size };
}

function defaultSquare() {
  const { naturalWidth: width, naturalHeight: height } = mediaMetrics();
  const size = Math.max(64, Math.round(Math.min(width, height) * 0.32));
  const x = (width - size) / 2;
  const y = Math.min(height - size, Math.max(0, height * 0.08));
  return clampSquare(x, y, size, width, height);
}

function resizeSquare(handle, start, point) {
  const x1 = start.x + start.size;
  const y1 = start.y + start.size;
  const anchors = {
    nw: [x1, y1], ne: [start.x, y1], se: [start.x, start.y], sw: [x1, start.y],
    n: [start.x + start.size / 2, y1], s: [start.x + start.size / 2, start.y],
    e: [start.x, start.y + start.size / 2], w: [x1, start.y + start.size / 2],
  };
  const [ax, ay] = anchors[handle];
  const side = Math.max(Math.abs(point.x - ax), Math.abs(point.y - ay), 64);
  let x = point.x < ax ? ax - side : ax;
  let y = point.y < ay ? ay - side : ay;
  if (handle === 'n' || handle === 's') x = ax - side / 2;
  if (handle === 'e' || handle === 'w') y = ay - side / 2;
  return clampSquare(x, y, side);
}

function layoutBox() {
  const media = mediaMetrics();
  if (!cropValue || !media.naturalWidth || !media.clientWidth) {
    cropBox.hidden = true;
    return;
  }
  const scale = media.clientWidth / media.naturalWidth;
  cropBox.hidden = false;
  cropBox.style.left = `${cropValue.x * scale}px`;
  cropBox.style.top = `${cropValue.y * scale}px`;
  cropBox.style.width = `${cropValue.size * scale}px`;
  cropBox.style.height = `${cropValue.size * scale}px`;
}

function rememberSource() {
  const media = mediaMetrics();
  cropSource = { width: media.naturalWidth, height: media.naturalHeight };
}

function showCropOnReady() {
  if (!cropValue) cropValue = defaultSquare();
  rememberSource();
  layoutBox();
}

function playPreview(video) {
  const play = video.play();
  if (play && typeof play.catch === 'function') play.catch(() => {});
}

function showIdleFile(file) {
  checkVideo(file, true);
  revoke(idleObjectUrl);
  idleObjectUrl = URL.createObjectURL(file);
  idleEmpty.hidden = true;
  idlePreview.hidden = false;
  idlePreview.src = idleObjectUrl;
  idlePickLabel.textContent = '更换待机视频';
  idlePickLabel.parentElement.title = file.name;
  idlePreview.addEventListener('loadeddata', () => playPreview(idlePreview), { once: true });
}

function showRemoteIdle(url) {
  revoke(idleObjectUrl);
  idleObjectUrl = null;
  idleEmpty.hidden = true;
  idlePreview.hidden = false;
  idlePreview.src = `${url}?t=${Date.now()}`;
  idlePickLabel.textContent = '更换待机视频';
  idlePreview.addEventListener('loadeddata', () => playPreview(idlePreview), { once: true });
}

function showWorkVideo(url, name) {
  workEmpty.hidden = true;
  workPreview.hidden = false;
  workPreview.src = url;
  workPickLabel.textContent = '更换口播视频';
  if (name) workPickLabel.parentElement.title = name;
  workPreview.addEventListener('loadeddata', () => playPreview(workPreview), { once: true });
}

function hideCropPanel() {
  cropPanel.hidden = true;
  cropBox.hidden = true;
  cropImage.removeAttribute('src');
  cropValue = null;
  pendingVideoCrop = false;
}

async function showWorkFile(file) {
  checkVideo(file, true);
  revoke(workVideoUrl);
  workVideoUrl = URL.createObjectURL(file);
  showWorkVideo(workVideoUrl, file.name);
  const previous = workPickLabel.textContent;
  workPickLabel.textContent = '正在截取第一帧…';
  let frameUrl;
  try {
    frameUrl = await firstFrameFromFile(file);
  } catch (failure) {
    workPickLabel.textContent = previous;
    hideCropPanel();
    throw failure;
  }
  revoke(workFrameUrl);
  workFrameUrl = frameUrl;
  cropValue = null;
  pendingVideoCrop = true;
  workPickLabel.textContent = '更换口播视频';
  cropPanel.hidden = false;
  cropImage.src = frameUrl;
  cropPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function showRemoteWork(url) {
  revoke(workVideoUrl);
  revoke(workFrameUrl);
  workVideoUrl = null;
  workFrameUrl = null;
  hideCropPanel();
  showWorkVideo(`${url}?t=${Date.now()}`);
}

function mapCrop(crop, fromW, fromH, toW, toH) {
  const sx = toW / fromW;
  const sy = toH / fromH;
  const scale = Math.min(sx, sy);
  return clampSquare(crop.x * sx, crop.y * sy, crop.size * scale, toW, toH);
}

async function putCrop(id, crop) {
  return readJson(await fetch(`/api/characters/${id}/crop`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(crop),
  }));
}

async function applyPendingCrop(character) {
  if (!cropValue || !cropSource) return false;
  const probe = new Image();
  probe.src = `${character.portraitUrl}?t=${Date.now()}`;
  await probe.decode();
  const mapped = mapCrop(
    cropValue, cropSource.width, cropSource.height, probe.naturalWidth, probe.naturalHeight,
  );
  await putCrop(character.id, mapped);
  return true;
}

function bindWell(well, input, onFile) {
  well.addEventListener('dragover', (event) => {
    event.preventDefault();
    well.classList.add('is-drop');
  });
  well.addEventListener('dragleave', () => well.classList.remove('is-drop'));
  well.addEventListener('drop', async (event) => {
    event.preventDefault();
    well.classList.remove('is-drop');
    const file = event.dataTransfer.files[0];
    if (!file) return;
    try {
      await onFile(file);
      const transfer = new DataTransfer();
      transfer.items.add(file);
      input.files = transfer.files;
      showError();
    } catch (failure) {
      showError(failure.message);
    }
  });
  input.addEventListener('change', async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      await onFile(file);
      showError();
    } catch (failure) {
      input.value = '';
      showError(failure.message);
    }
  });
}

async function loadExisting(id) {
  const payload = await readJson(await fetch('/api/characters'));
  const item = (payload.characters || []).find((entry) => entry.id === id);
  if (!item) throw new Error('找不到该形象。');
  idInput.value = item.id;
  nameInput.value = item.name;
  idleInput.required = workInput.required = false;
  save.textContent = '保存修改';
  editorTitle.textContent = '更换素材';
  document.title = `更换素材 · ${item.name}`;
  showRemoteIdle(item.idleUrl);
  showRemoteWork(item.workUrl);
}

cropImage.addEventListener('load', showCropOnReady);
window.addEventListener('resize', layoutBox);
cropStage.addEventListener('pointerdown', (event) => {
  if (!mediaMetrics().naturalWidth || event.button) return;
  event.preventDefault();
  const point = naturalPoint(event);
  const handle = event.target.closest('.crop-handle');
  if (handle) {
    drag = { mode: 'resize', handle: handle.dataset.handle, start: { ...cropValue } };
  } else if (event.target.closest('#crop-box') && cropValue) {
    drag = { mode: 'move', origin: point, start: { ...cropValue } };
  } else {
    return;
  }
  try {
    cropStage.setPointerCapture(event.pointerId);
  } catch {
    /* some browsers reject synthetic or already-captured pointers */
  }
});
cropStage.addEventListener('pointermove', (event) => {
  if (!drag) return;
  const point = naturalPoint(event);
  if (drag.mode === 'move') {
    cropValue = clampSquare(
      drag.start.x + point.x - drag.origin.x,
      drag.start.y + point.y - drag.origin.y,
      drag.start.size,
    );
  } else {
    cropValue = resizeSquare(drag.handle, drag.start, point);
  }
  rememberSource();
  layoutBox();
});
cropStage.addEventListener('pointerup', () => {
  drag = null;
});
cropStage.addEventListener('pointercancel', () => {
  drag = null;
});
idleEmpty.addEventListener('click', () => idleInput.click());
workEmpty.addEventListener('click', () => workInput.click());
bindWell(byId('idle-well'), idleInput, showIdleFile);
bindWell(byId('work-well'), workInput, showWorkFile);
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (busy) return;
  try {
    const name = nameInput.value.trim();
    if (!name) throw new Error('请填写形象名称。');
    if (name.length > configuration.maxName) throw new Error('形象名称最多 40 个字符。');
    const editing = !!idInput.value;
    const workChanged = !!workInput.files[0];
    checkVideo(idleInput.files[0], !editing);
    checkVideo(workInput.files[0], !editing);
    const body = new FormData();
    body.set('name', name);
    if (idleInput.files[0]) body.set('idle', idleInput.files[0]);
    if (workInput.files[0]) body.set('work', workInput.files[0]);
    busy = true;
    save.disabled = true;
    showError();
    const response = await fetch(editing ? `/api/characters/${idInput.value}` : '/api/characters', {
      method: editing ? 'PATCH' : 'POST',
      body,
    });
    const saved = await readJson(response);
    if (pendingVideoCrop && cropValue && cropSource && (!editing || workChanged)) {
      await applyPendingCrop(saved);
    }
    location.assign('/characters');
  } catch (failure) {
    showError(failure.message);
    busy = false;
    save.disabled = false;
  }
});

fetch('/api/config').then((response) => {
  if (!response.ok) throw new Error('配置加载失败');
  return response.json();
}).then((config) => {
  configuration = config;
  nameInput.maxLength = config.maxName;
  if (editMatch) return loadExisting(editMatch[1]);
  idleInput.required = workInput.required = true;
  nameInput.focus();
}).catch((failure) => showError(failure.message || '口播服务配置获取失败，请刷新页面重试。'));
