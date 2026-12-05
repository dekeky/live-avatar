'use strict';

const byId = (id) => document.getElementById(id);
const form = byId('script-form');
const script = byId('script');
const scriptFile = byId('script-file');
const importScript = byId('import-script');
const speaker = byId('speaker');
const language = byId('language');
const character = byId('character');
const video = byId('video');
const viewport = byId('viewport');
const placeholder = byId('placeholder');
const start = byId('start');
const stop = byId('stop');
const status = byId('status');
const clock = byId('clock');
const error = byId('error');
const frameRate = byId('frame-rate');
const languageNames = {
  Auto: '自动识别', Chinese: '中文', English: '英语', Japanese: '日语', Korean: '韩语',
  German: '德语', French: '法语', Russian: '俄语', Portuguese: '葡萄牙语', Spanish: '西班牙语', Italian: '意大利语',
};
const stageNames = {
  idle: '等待预览', connecting: '正在连接', preview: '预览中',
  synthesizing: '正在合成语音', generating: '正在生成画面', buffering: '正在缓冲',
  playing: '口播中', done: '已播完', stopped: '已停止', error: '口播失败',
};
let configuration;
let session;
let desktop;
let nativeDesktop;
const desktopToken = globalThis.crypto?.getRandomValues
  ? Array.from(crypto.getRandomValues(new Uint8Array(24)), (byte) => byte.toString(16).padStart(2, '0')).join('')
  : null;
let characters = [];

function setStage(stage) {
  if (status.dataset.stage !== stage && stageNames[stage]) {
    status.dataset.stage = stage;
    status.querySelector('b').textContent = stageNames[stage];
  }
}

function showError(message = '') {
  error.textContent = message;
  error.hidden = !message;
}

function setClock(seconds) {
  const time = Math.floor(seconds);
  const minutes = String(Math.floor(time / 60)).padStart(2, '0');
  clock.textContent = `${minutes}:${String(time % 60).padStart(2, '0')}`;
}

function updateControls() {
  byId('character-count').textContent = `${script.value.length} / ${script.maxLength}`;
  const speaking = !!session?.speaking;
  start.disabled = !configuration || speaking || !script.value.trim() || !character.value;
  stop.disabled = !speaking;
  speaker.disabled = language.disabled = !configuration || speaking;
  character.disabled = !configuration || speaking;
  importScript.disabled = !configuration || speaking;
  for (const pick of document.querySelectorAll('#character-picks .character-pick')) {
    pick.disabled = character.disabled;
  }
}

function selectedCharacter() {
  return characters.find((item) => item.id === character.value);
}

function resetPreview(message) {
  viewport.classList.remove('is-connecting', 'is-connected');
  byId('portrait-stage').classList.remove('is-live');
  video.hidden = true;
  video.pause();
  video.srcObject = null;
  placeholder.hidden = false;
  placeholder.textContent = message || '点击建立实时预览';
  frameRate.textContent = '等待视频流';
}

function fillCharacters(items) {
  characters = items;
  const previous = localStorage.getItem('avatar.characterId');
  character.replaceChildren();
  for (const item of items) {
    const label = item.crop ? item.name : `${item.name}（未框选头部）`;
    character.add(new Option(label, item.id));
  }
  const initial = items.find((item) => item.id === previous)?.id
    ?? items.find((item) => item.crop)?.id
    ?? items[0]?.id
    ?? '';
  character.value = initial;
  if (initial) localStorage.setItem('avatar.characterId', initial);
  paintCharacterPicks();
}

function paintCharacterPicks() {
  const picks = byId('character-picks');
  if (!picks) return;
  picks.replaceChildren();
  if (!characters.length) {
    const note = document.createElement('p');
    note.className = 'character-empty';
    const lead = document.createTextNode('还没有形象。');
    const link = document.createElement('a');
    link.href = '/characters';
    link.textContent = '去形象管理添加';
    note.append(lead, link);
    picks.append(note);
    return;
  }
  for (const item of characters) {
    const option = document.createElement('button');
    option.type = 'button';
    option.className = 'character-pick';
    option.setAttribute('role', 'option');
    option.setAttribute('aria-selected', character.value === item.id ? 'true' : 'false');
    option.disabled = character.disabled;
    if (!item.crop) option.classList.add('is-pending');
    const img = document.createElement('img');
    img.src = item.portraitUrl;
    img.alt = '';
    const caption = document.createElement('span');
    caption.textContent = item.name;
    option.append(img, caption);
    option.addEventListener('click', () => {
      if (character.disabled) return;
      character.value = item.id;
      character.dispatchEvent(new Event('change'));
      paintCharacterPicks();
    });
    picks.append(option);
  }
}

const studioSource = new URL(document.currentScript.src);
function studioModule(name) {
  const url = new URL(name, studioSource);
  url.search = studioSource.search;
  return import(url.href);
}

studioModule('./desktop-setup.js').then(({ NativeDesktop }) => {
  nativeDesktop = new NativeDesktop({
    token: desktopToken, connectPreview, hasCharacter: () => Boolean(selectedCharacter()?.crop),
  });
  nativeDesktop.setEnabled(Boolean(configuration?.desktopOverlay));
}).catch(() => {
  const message = byId('desktop-message');
  message.textContent = '桌面形象加载失败，请刷新页面重试。';
  message.hidden = false;
});

const desktopVideo = byId('desktop-video');
studioModule('./desktop-pip.js').then(({ DesktopPreview }) => {
  const button = byId('browser-pip-toggle');
  button.addEventListener('click', () => byId('desktop-setup').close());
  desktop = new DesktopPreview(button, desktopVideo, byId('browser-pip-message'), connectPreview);
  if (configuration) desktop.setPoster(selectedCharacter()?.portraitUrl);
  desktop.setTrack(session?.media.getVideoTracks()[0] ?? null);
  desktop.updateButton();
}).catch(() => {
  byId('browser-pip-toggle').hidden = true;
});

class PreviewSession {
  constructor() {
    this.connection = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
    this.abort = new AbortController();
    this.media = new MediaStream();
    this.messages = Promise.resolve();
    this.closed = false;
    this.connected = false;
    this.speaking = false;
    this.pendingSpeech = null;
  }

  async open(characterId) {
    const connection = this.connection;
    const signal = this.abort.signal;
    video.srcObject = this.media;
    video.hidden = false;
    video.addEventListener('playing', () => this.showVideo(), { signal });
    video.play().catch((failure) => {
      if (!this.closed && failure.name === 'NotAllowedError') {
        video.controls = true;
        this.showVideo();
      }
    });
    connection.addEventListener('track', ({ track }) => {
      this.media.addTrack(track);
      if (track.kind === 'video') desktop?.setTrack(track);
    }, { signal });
    connection.addEventListener('connectionstatechange', () => {
      if (connection.connectionState === 'failed') this.fail('无法建立媒体直连，请重试。');
    }, { signal });
    connection.addTransceiver('audio', { direction: 'recvonly' });
    connection.addTransceiver('video', { direction: 'recvonly' });
    const offer = await connection.createOffer();
    if (this.closed) return;
    await connection.setLocalDescription(offer);
    if (connection.iceGatheringState !== 'complete') {
      await new Promise((resolve) => {
        const done = () => {
          clearTimeout(timer);
          connection.removeEventListener('icegatheringstatechange', onGather);
          resolve();
        };
        const onGather = () => {
          if (connection.iceGatheringState === 'complete') done();
        };
        const timer = setTimeout(done, 300);
        connection.addEventListener('icegatheringstatechange', onGather);
      });
    }
    if (this.closed) return;
    const url = new URL('/ws/session', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = this.socket = new WebSocket(url);
    socket.addEventListener('open', () => {
      socket.send(JSON.stringify({
        type: 'offer',
        sdp: connection.localDescription.sdp,
        character_id: characterId || null,
        ...(desktopToken && configuration.desktopOverlay ? { desktop_token: desktopToken } : {}),
      }));
    }, { signal });
    socket.addEventListener('message', ({ data }) => {
      this.messages = this.messages.then(() => this.receive(data)).catch((failure) => this.fail(failure.message));
    }, { signal });
    socket.addEventListener('close', () => {
      this.messages.then(() => {
        if (!this.closed) this.fail('预览连接已断开，请重新点击预览。');
      });
    }, { signal });
    socket.addEventListener('error', () => this.fail('无法连接预览服务。'), { signal });
  }

  showVideo() {
    if (this.closed || this.revealed) return;
    this.revealed = true;
    placeholder.hidden = true;
    video.hidden = false;
    byId('portrait-stage').classList.add('is-live');
  }

  async receive(data) {
    if (this.closed) return;
    const event = JSON.parse(data);
    if (event.type === 'answer') {
      await this.connection.setRemoteDescription({ type: 'answer', sdp: event.sdp });
    } else if (event.type === 'meta') {
      frameRate.textContent = event.fps + ' FPS';
    } else if (event.type === 'status' || event.type === 'playback') {
      const preview = event.type === 'status' && event.stage === 'preview';
      if (preview) {
        this.connected = true;
        this.speaking = false;
        viewport.classList.remove('is-connecting');
        viewport.classList.add('is-connected');
      }
      if (event.stage === 'synthesizing' || event.stage === 'generating' || event.stage === 'playing') {
        this.speaking = true;
      }
      setStage(event.stage);
      if (event.type === 'playback') setClock(event.seconds);
      if (preview && this.pendingSpeech) {
        const request = this.pendingSpeech;
        this.pendingSpeech = null;
        this.speak(request);
      }
      updateControls();
    } else if (event.type === 'done') {
      setClock(event.seconds);
      this.speaking = false;
      updateControls();
    } else if (event.type === 'error') {
      if (this.connected) {
        this.speaking = false;
        setStage('error');
        showError(event.message);
        updateControls();
        return;
      }
      this.fail(event.message);
    }
  }

  speak(request) {
    if (this.closed || this.speaking) return;
    this.speaking = true;
    if (this.connected) {
      this.socket.send(JSON.stringify({ type: 'speak', request }));
    } else {
      this.pendingSpeech = request;
    }
    updateControls();
  }

  cancel() {
    if (this.connected && this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'cancel' }));
    }
    this.pendingSpeech = null;
    this.speaking = false;
    updateControls();
  }

  fail(message) {
    dropSession(this, 'error', message);
  }

  close() {
    this.closed = true;
    this.connected = false;
    this.speaking = false;
    this.abort.abort();
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'close' }));
    }
    this.socket?.close();
    video.controls = false;
    video.pause();
    video.srcObject = null;
    video.hidden = true;
    desktop?.setTrack(null);
    this.connection.close();
  }
}

function dropSession(current, stage, message) {
  if (!current || session !== current) return;
  session = undefined;
  current.close();
  setStage(stage);
  showError(message);
  resetPreview();
  updateControls();
}

function connectPreview() {
  if (session || !configuration) return session;
  if (!character.value) {
    showError('请先在形象管理中添加形象。');
    return;
  }
  showError();
  setStage('connecting');
  placeholder.textContent = '正在连接…';
  viewport.classList.add('is-connecting');
  viewport.classList.remove('is-connected');
  try {
    const current = session = new PreviewSession();
    updateControls();
    current.open(character.value).catch((failure) => {
      current.fail(failure.message || '无法建立预览连接。');
    });
    return current;
  } catch (failure) {
    resetPreview();
    setStage('error');
    showError(failure.message || '无法建立预览连接。');
  }
}

script.addEventListener('input', updateControls);
script.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
});
importScript.addEventListener('click', () => scriptFile.click());
scriptFile.addEventListener('change', async () => {
  const file = scriptFile.files[0];
  scriptFile.value = '';
  if (!file) return;
  try {
    if (file.size > configuration.maxText * 4 + 3) throw new Error(`文稿最多 ${configuration.maxText} 个字符。`);
    const text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()).trim();
    if (!text) throw new Error('文稿为空。');
    if (text.length > configuration.maxText) throw new Error(`文稿最多 ${configuration.maxText} 个字符。`);
    script.value = text;
    showError();
    updateControls();
  } catch (failure) {
    showError(failure instanceof TypeError ? '请导入 UTF-8 编码的 TXT 文稿。' : failure.message);
  }
});
character.addEventListener('change', () => {
  localStorage.setItem('avatar.characterId', character.value);
  if (session) dropSession(session, 'idle');
  desktop?.setPoster(selectedCharacter()?.portraitUrl);
  if (desktop?.active || nativeDesktop?.active) connectPreview();
});
const zoomMin = 60;
const zoomMax = 200;
const zoomStep = 10;
const zoomInput = byId('zoom');
const zoomValue = byId('zoom-value');

function currentZoom() {
  return Number(zoomInput.value);
}

function setZoom(percent) {
  const value = Math.min(zoomMax, Math.max(zoomMin, Math.round(percent / zoomStep) * zoomStep));
  zoomInput.value = String(value);
  zoomValue.textContent = `${value}%`;
  video.style.transform = value === 100 ? '' : `scale(${value / 100})`;
}

viewport.addEventListener('click', () => connectPreview());
viewport.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    connectPreview();
  }
});
viewport.addEventListener('wheel', (event) => {
  event.preventDefault();
  setZoom(currentZoom() + (event.deltaY > 0 ? -zoomStep : zoomStep));
}, { passive: false });
byId('zoom-out').addEventListener('click', () => setZoom(currentZoom() - zoomStep));
byId('zoom-in').addEventListener('click', () => setZoom(currentZoom() + zoomStep));
zoomInput.addEventListener('input', () => setZoom(currentZoom()));
setZoom(100);
stop.addEventListener('click', () => {
  if (!session?.speaking) return;
  session.cancel();
  setStage('stopped');
});
form.addEventListener('submit', (event) => {
  event.preventDefault();
  if (start.disabled) return;
  const chosen = selectedCharacter();
  if (!chosen?.crop) {
    setStage('error');
    showError(chosen ? '请先框选数字人头部。' : '请先选择形象。');
    return;
  }
  showError();
  setClock(0);
  connectPreview()?.speak({
    text: script.value.trim(),
    speaker: speaker.value,
    language: language.value,
  });
});

updateControls();
resetPreview();
Promise.all([fetch('/api/config'), fetch('/api/characters')]).then((responses) => {
  if (responses.some((response) => !response.ok)) throw new Error('配置加载失败');
  return Promise.all(responses.map((response) => response.json()));
}).then(([config, payload]) => {
  configuration = config;
  nativeDesktop?.setEnabled(Boolean(config.desktopOverlay));
  for (const voice of config.speakers) speaker.add(new Option(voice.replaceAll('_', ' '), voice));
  for (const name of config.languages) language.add(new Option(languageNames[name], name));
  script.maxLength = config.maxText;
  if (config.demo) {
    byId('mode').hidden = false;
    byId('mode').textContent = 'CPU 演示 · 合成测试音与示意画面';
  } else if (config.voiceOnly) {
    byId('mode').hidden = false;
    byId('mode').textContent = '语音模式 · 口型生成暂不可用';
  }
  fillCharacters(payload.characters || []);
  desktop?.setPoster(selectedCharacter()?.portraitUrl);
  updateControls();
}).catch(() => showError('口播服务配置获取失败，请刷新页面重试。'));
