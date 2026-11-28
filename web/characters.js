'use strict';

const byId = (id) => document.getElementById(id);
const form = byId('character-form');
const list = byId('character-list');
const empty = byId('empty');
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
const suffix = /\.(mp4|webm|mov|m4v)$/i;
let configuration;
let busy = false;
let cropTarget = null;
let cropValue = null;
let drag = null;

function showError(message = '') {
  error.textContent = message;
  error.hidden = !message;
}

function resetForm() {
  form.hidden = true;
  form.reset();
  idInput.value = '';
  idleInput.required = workInput.required = true;
  save.textContent = '保存形象';
}

function closeCrop() {
  cropPanel.hidden = true;
  cropTarget = null;
  cropValue = null;
  cropBox.hidden = true;
  drag = null;
  cropImage.removeAttribute('src');
}

function apiError(payload, fallback) {
  if (payload && typeof payload.detail === 'string') return payload.detail;
  return fallback;
}

function checkVideo(file, required) {
  if (!file) {
    if (required) throw new Error('请上传未工作的静态视频和工作时的动态视频。');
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

function naturalPoint(event) {
  const rect = cropImage.getBoundingClientRect();
  const x = (event.clientX - rect.left) * cropImage.naturalWidth / rect.width;
  const y = (event.clientY - rect.top) * cropImage.naturalHeight / rect.height;
  return {
    x: Math.max(0, Math.min(cropImage.naturalWidth, x)),
    y: Math.max(0, Math.min(cropImage.naturalHeight, y)),
  };
}

function clampSquare(x, y, size) {
  const width = cropImage.naturalWidth;
  const height = cropImage.naturalHeight;
  size = Math.max(64, Math.min(Math.round(size), width, height));
  x = Math.max(0, Math.min(Math.round(x), width - size));
  y = Math.max(0, Math.min(Math.round(y), height - size));
  return { x, y, size };
}

function defaultSquare() {
  const width = cropImage.naturalWidth;
  const height = cropImage.naturalHeight;
  const size = Math.max(64, Math.round(Math.min(width, height) * 0.56));
  return clampSquare((width - size) / 2, (height - size) / 2, size);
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
  if (!cropValue || !cropImage.naturalWidth || !cropImage.clientWidth) {
    cropBox.hidden = true;
    return;
  }
  const scale = cropImage.clientWidth / cropImage.naturalWidth;
  cropBox.hidden = false;
  cropBox.style.left = `${cropValue.x * scale}px`;
  cropBox.style.top = `${cropValue.y * scale}px`;
  cropBox.style.width = `${cropValue.size * scale}px`;
  cropBox.style.height = `${cropValue.size * scale}px`;
}

function openCrop(item) {
  resetForm();
  cropTarget = item;
  cropValue = item.crop;
  cropPanel.hidden = false;
  cropImage.src = `${item.portraitUrl}?t=${Date.now()}`;
  cropBox.hidden = true;
  cropPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function render(characters) {
  list.replaceChildren();
  empty.hidden = characters.length > 0;
  for (const item of characters) {
    const row = document.createElement('li');
    row.className = 'roster-row';
    const still = document.createElement('img');
    still.src = item.portraitUrl;
    still.alt = item.name;
    const meta = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = item.name;
    const hint = document.createElement('small');
    hint.textContent = item.crop ? '已框选头部' : '尚未框选头部，口播前请先框选';
    meta.append(title, hint);
    const actions = document.createElement('div');
    actions.className = 'roster-actions';
    const crop = document.createElement('button');
    crop.type = 'button';
    crop.className = 'ghost-button';
    crop.textContent = item.crop ? '调整头部' : '框选头部';
    crop.addEventListener('click', () => {
      showError();
      openCrop(item);
    });
    const edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'ghost-button';
    edit.textContent = '编辑';
    edit.addEventListener('click', () => {
      closeCrop();
      idInput.value = item.id;
      nameInput.value = item.name;
      idleInput.value = workInput.value = '';
      idleInput.required = workInput.required = false;
      save.textContent = '保存修改';
      form.hidden = false;
      nameInput.focus();
    });
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'ghost-button danger';
    remove.textContent = '删除';
    remove.addEventListener('click', async () => {
      if (!confirm('删除该形象？口播台将无法再选用它。')) return;
      showError();
      const response = await fetch(`/api/characters/${item.id}`, { method: 'DELETE' });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        showError(apiError(payload, '删除失败，请重试。'));
        return;
      }
      if (idInput.value === item.id) resetForm();
      if (cropTarget && cropTarget.id === item.id) closeCrop();
      await load();
    });
    actions.append(crop, edit, remove);
    row.append(still, meta, actions);
    list.append(row);
  }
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
byId('new-character').addEventListener('click', () => {
  closeCrop();
  resetForm();
  idleInput.required = workInput.required = true;
  save.textContent = '保存形象';
  form.hidden = false;
  nameInput.focus();
});
byId('cancel-character').addEventListener('click', () => {
  resetForm();
  showError();
});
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
    resetForm();
    await load();
    if (!editing || workChanged) openCrop(saved);
  } catch (failure) {
    showError(failure.message);
  } finally {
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
  return load();
}).catch(() => showError('口播服务配置获取失败，请刷新页面重试。'));
