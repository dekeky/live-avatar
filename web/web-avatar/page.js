import { PreviewSession } from '../media/preview-session.js';
import { WebAvatar } from '../media/web-avatar.js';

const byId = (id) => document.getElementById(id);
const form = byId('script-form');
const script = byId('script');
const start = byId('start');
const stop = byId('stop');
const enableSound = byId('enable-sound');
const status = byId('status');
const video = byId('video');
const portrait = new WebAvatar(video);

const stages = {
  synthesizing: '正在合成语音',
  generating: '正在生成画面',
  buffering: '正在缓冲',
  playing: '正在播报',
};

let configuration;
let characterId = null;
let session;

function setStatus(stage, message) {
  status.dataset.stage = stage;
  if (status.textContent !== message) status.textContent = message;
}

function updateControls() {
  const speaking = Boolean(session?.speaking);
  start.disabled = !configuration || speaking || !script.value.trim();
  stop.disabled = !speaking;
}

function closeSession() {
  session?.close();
  session = undefined;
  enableSound.hidden = true;
  portrait.showPortrait();
  updateControls();
}

function showFailure(message) {
  closeSession();
  setStatus('error', message || '播报失败，请重试。');
}

function report(current, event) {
  if (session !== current) return;
  if (event.type === 'autoplay-blocked') {
    enableSound.hidden = false;
  } else if (event.type === 'video-playing') {
    enableSound.hidden = true;
  } else if (event.type === 'done') {
    setStatus('done', '播报完成');
  } else if (event.type === 'connection-error' || event.type === 'error') {
    showFailure(event.message);
    return;
  } else if (stages[event.stage]) {
    setStatus(event.stage, stages[event.stage]);
  }
  updateControls();
}

function openSession() {
  if (session) return session;
  const current = new PreviewSession(video, characterId, (event) => report(current, event));
  session = current;
  current.open().catch((failure) => current.fail(failure.message));
  return current;
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  if (start.disabled) return;
  setStatus('connecting', '正在准备播报');
  try {
    openSession().speak({
      text: script.value.trim(),
      speaker: configuration.speakers[0],
      language: 'Auto',
    });
  } catch (failure) {
    showFailure(failure.message);
  }
});

script.addEventListener('input', updateControls);
stop.addEventListener('click', () => {
  closeSession();
  setStatus('stopped', '已停止');
});
enableSound.addEventListener('click', () => {
  video.play().catch(() => setStatus('error', '无法播放声音，请重试。'));
});
window.addEventListener('pagehide', () => {
  if (!session) return;
  closeSession();
  setStatus('ready', '等待播报');
});

async function json(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error('无法连接数字人服务');
  return response.json();
}

Promise.all([json('/api/config'), json('/api/characters')]).then(([config, payload]) => {
  const character = payload.characters.find((item) => item.crop && item.portraitUrl);
  portrait.setPortrait(character?.portraitUrl || '/api/portrait');
  configuration = config;
  characterId = character?.id || null;
  script.maxLength = config.maxText;
  setStatus('ready', '等待播报');
  updateControls();
}).catch(() => {
  setStatus('error', '数字人加载失败，请刷新页面。');
});
