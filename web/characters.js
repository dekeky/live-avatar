'use strict';

const byId = (id) => document.getElementById(id);
const list = byId('character-list');
const empty = byId('empty');
const error = byId('error');
const cropPanel = byId('crop-panel');
const cropStage = byId('crop-stage');
const cropImage = byId('crop-image');
const cropBox = byId('crop-box');
const motionOk = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
let busy = false;
let cropTarget = null;
let cropValue = null;
let drag = null;

function showError(message = '') {
  error.textContent = message;
  error.hidden = !message;
}

function apiError(payload, fallback) {
  if (payload && typeof payload.detail === 'string') return payload.detail;
  return fallback;
}

async function readJson(response) {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(apiError(payload, '请求失败，请重试。'));
  return payload;
}

function mediaMetrics() {
  return {
    naturalWidth: cropImage.naturalWidth,
    naturalHeight: cropImage.naturalHeight,
    clientWidth: cropImage.clientWidth,
  };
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

function closeCrop() {
  cropPanel.hidden = true;
  cropTarget = null;
  cropValue = null;
  cropBox.hidden = true;
  drag = null;
  cropImage.removeAttribute('src');
}

function openCrop(item) {
  cropTarget = item;
  cropValue = item.crop;
  cropBox.hidden = true;
  cropPanel.hidden = false;
  cropImage.src = `${item.portraitUrl}?t=${Date.now()}`;
  cropPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function playPreview(video) {
  const play = video.play();
  if (play && typeof play.catch === 'function') play.catch(() => {});
}

function modeButton(label, mode, current, onPick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'cast-mode';
  button.dataset.mode = mode;
  button.textContent = label;
  button.setAttribute('aria-pressed', mode === current ? 'true' : 'false');
  button.addEventListener('click', (event) => {
    event.stopPropagation();
    onPick(mode);
  });
  return button;
}

function playCard(video, url, still) {
  if (video.getAttribute('data-src') !== url) {
    video.src = url;
    video.setAttribute('data-src', url);
  }
  video.classList.add('is-on');
  still.classList.add('is-dim');
  playPreview(video);
}

function stopCard(video, still) {
  video.pause();
  video.classList.remove('is-on');
  still.classList.remove('is-dim');
}

function addTile() {
  const item = document.createElement('li');
  item.className = 'cast-tile-new';
  const link = document.createElement('a');
  link.href = '/characters/new';
  const plus = document.createElement('span');
  plus.className = 'plus';
  plus.textContent = '+';
  const label = document.createElement('span');
  label.textContent = '新建形象';
  link.append(plus, label);
  item.append(link);
  return item;
}

function render(characters) {
  list.replaceChildren();
  empty.hidden = characters.length > 0;
  if (!characters.length) return;
  for (const item of characters) {
    const card = document.createElement('li');
    card.className = 'cast-card';
    if (!item.crop) card.classList.add('needs-crop');

    const stage = document.createElement('div');
    stage.className = 'cast-card-stage';
    const still = document.createElement('img');
    still.src = item.portraitUrl;
    still.alt = item.name;
    const motion = document.createElement('video');
    motion.muted = true;
    motion.loop = true;
    motion.playsInline = true;
    motion.preload = 'none';
    let mode = 'idle';
    const modes = document.createElement('div');
    modes.className = 'cast-card-modes';
    const setMode = (next) => {
      mode = next;
      for (const button of modes.querySelectorAll('button')) {
        button.setAttribute('aria-pressed', button.dataset.mode === mode ? 'true' : 'false');
      }
      playCard(motion, next === 'work' ? item.workUrl : item.idleUrl, still);
    };
    modes.append(modeButton('待机', 'idle', mode, setMode), modeButton('口播', 'work', mode, setMode));
    stage.append(still, motion, modes);
    if (item.crop && item.headUrl) {
      const head = document.createElement('img');
      head.className = 'cast-head-chip';
      head.src = item.headUrl;
      head.alt = `${item.name}的头部`;
      stage.append(head);
    }
    if (!item.crop) {
      const prompt = document.createElement('button');
      prompt.type = 'button';
      prompt.className = 'cast-crop-prompt';
      prompt.textContent = '框选头部后即可口播';
      prompt.addEventListener('click', () => {
        showError();
        openCrop(item);
      });
      stage.append(prompt);
    }
    stage.addEventListener('mouseenter', () => {
      if (!motionOk) return;
      playCard(motion, mode === 'work' ? item.workUrl : item.idleUrl, still);
    });
    stage.addEventListener('mouseleave', () => stopCard(motion, still));

    const caption = document.createElement('div');
    caption.className = 'cast-caption';
    const title = document.createElement('strong');
    title.textContent = item.name;
    const hint = document.createElement('small');
    hint.textContent = item.crop ? '头部已框选，可用于口播' : '还差一步：框住头部';
    caption.append(title, hint);

    const actions = document.createElement('div');
    actions.className = 'cast-card-actions';
    const crop = document.createElement('button');
    crop.type = 'button';
    crop.className = 'ghost-button';
    crop.textContent = item.crop ? '调整头部' : '框选头部';
    crop.addEventListener('click', () => {
      showError();
      openCrop(item);
    });
    const edit = document.createElement('a');
    edit.className = 'ghost-button';
    edit.href = `/characters/${item.id}/edit`;
    edit.textContent = '更换素材';
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'ghost-button danger';
    remove.textContent = '删除';
    remove.addEventListener('click', async () => {
      if (!confirm(`删除「${item.name}」？口播台将无法再选用它。`)) return;
      showError();
      const response = await fetch(`/api/characters/${item.id}`, { method: 'DELETE' });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        showError(apiError(payload, '删除失败，请重试。'));
        return;
      }
      if (cropTarget && cropTarget.id === item.id) closeCrop();
      await load();
    });
    actions.append(crop, edit, remove);
    card.append(stage, caption, actions);
    list.append(card);
  }
  list.append(addTile());
}

async function load() {
  const payload = await readJson(await fetch('/api/characters'));
  render(payload.characters || []);
}

cropImage.addEventListener('load', () => {
  if (!cropValue) cropValue = defaultSquare();
  layoutBox();
});
window.addEventListener('resize', layoutBox);
cropStage.addEventListener('pointerdown', (event) => {
  if (!cropImage.naturalWidth || event.button) return;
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
  layoutBox();
});
cropStage.addEventListener('pointerup', () => {
  drag = null;
});
cropStage.addEventListener('pointercancel', () => {
  drag = null;
});
byId('save-crop').addEventListener('click', async () => {
  if (!cropTarget || busy) return;
  if (!cropValue) {
    showError('请框住数字人头部。');
    return;
  }
  try {
    busy = true;
    showError();
    await readJson(await fetch(`/api/characters/${cropTarget.id}/crop`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(cropValue),
    }));
    closeCrop();
    await load();
  } catch (failure) {
    showError(failure.message);
  } finally {
    busy = false;
  }
});
byId('cancel-crop').addEventListener('click', () => {
  closeCrop();
  showError();
});

load().catch(() => showError('口播服务配置获取失败，请刷新页面重试。'));
