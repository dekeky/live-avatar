import { detectConversation, watchReplies } from '../web/agent-avatar/conversations.js';
import { PreviewSession, filterScriptText } from '../web/media/preview-session.js';
import { WebAvatar } from '../web/media/web-avatar.js';
import { mountAvatarLayout } from './avatar-layout.js';

const widgetCSS = [
  ':host{all:initial;position:fixed;left:0;top:0;z-index:2147483646;pointer-events:none}',
  ':host([hidden]),[hidden]{display:none!important}',
  'canvas{display:block;width:100%;height:auto}',
  'video{position:absolute;top:0;right:0;width:1px;height:1px;opacity:0}',
].join('');

function splitReply(text, limit) {
  const input = Array.from(text.trim());
  const chunks = [];
  let offset = 0;
  while (offset < input.length) {
    let length = Math.min(limit, input.length - offset);
    if (offset + length < input.length) {
      for (let i = length - 1; i >= Math.floor(length * .6); i--) {
        if (/[\n。！？.!?]/.test(input[offset + i])) {
          length = i + 1;
          break;
        }
      }
    }
    const chunk = input.slice(offset, offset + length).join('').trim();
    if (chunk) chunks.push(chunk);
    offset += length;
  }
  return chunks;
}

function defaultSite(adapter) {
  const pathname = adapter.name === 'FinClaw' ? '/chat' : adapter.name === 'DeepSeek' ? '/a/chat/' : '/';
  return { url: location.origin + pathname, label: adapter.name };
}

export function startAgentWidget(api) {
  const marker = Symbol.for('agent-avatar.widget');
  const previous = globalThis[marker];
  if (typeof previous === 'function') {
    previous();
    return;
  }
  previous?.closeWidget?.();

  let adapter;
  let prefs;
  let activeSite;
  let settingsRevision = 0;
  let host;
  let avatar;
  let video;
  let setup;
  let config;
  let selectedCharacter;
  let avatarRevision = 0;
  let avatarError;
  let characterId = null;
  let stopWatching;
  let session;
  let queue = [];
  let playing = false;
  let spoken = 0;
  let needsAudio = false;
  let status = '正在检测对话';
  let lastReport;

  function state() {
    return {
      found: Boolean(adapter),
      site: adapter ? defaultSite(adapter) : null,
      joined: Boolean(activeSite),
      needsAudio,
      status,
    };
  }

  function report() {
    const value = state();
    const serial = JSON.stringify(value);
    if (serial !== lastReport) {
      lastReport = serial;
      api.report(value);
    }
  }

  function setStatus(message) {
    status = message;
    report();
  }

  function scan() {
    if (adapter) return;
    const found = detectConversation();
    if (!found) return;
    adapter = found;
    observer.disconnect();
    applySettings();
  }

  async function refreshSettings() {
    const revision = ++settingsRevision;
    try {
      const latest = await api.request({ type: 'settings' });
      if (revision !== settingsRevision) return;
      prefs = latest;
      applySettings();
    } catch (error) {
      setStatus(error.message || '数字人暂不可用。');
    }
  }

  function applySettings() {
    if (!adapter || !prefs) return;
    activeSite = prefs.sites.find((site) => site.origin === location.origin);
    const visible = activeSite && !activeSite.hidden;
    if (visible) {
      if (!host) mount();
      const selection = prefs.characterId ?? null;
      if (selection !== selectedCharacter) {
        if (stopWatching) stopReplies();
        avatar.setPortraitFrame(null);
        selectedCharacter = selection;
        config = undefined;
        avatarError = undefined;
        setup = loadAvatar(selection);
      }
    }
    if (host) host.hidden = !visible;
    if (!visible || activeSite.paused) {
      if (stopWatching) stopReplies();
      setStatus(!activeSite ? '发现 ' + adapter.name + ' 对话' : activeSite.hidden ? '数字人已隐藏' : '播报已暂停');
    } else if (!stopWatching) {
      stopWatching = watchReplies(document, adapter, queueReply);
      setStatus(avatarError || '等待新回答');
      syncPreview();
    }
  }

  function mount() {
    document.getElementById('live-avatar-agent')?.remove();
    host = document.createElement('div');
    host.id = 'live-avatar-agent';
    const root = host.attachShadow({ mode: 'closed' });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(widgetCSS);
    root.adoptedStyleSheets = [sheet];
    root.innerHTML = '<div id="web-avatar" hidden><canvas id="avatar-frame" aria-label="数字人形象" role="img"></canvas></div>'
      + '<video id="video" playsinline autoplay aria-hidden="true"></video>';
    document.documentElement.append(host);
    const canvas = root.getElementById('avatar-frame');
    video = root.getElementById('video');
    avatar = new WebAvatar(video, { root });
    mountAvatarLayout(host, canvas, {
      initial: activeSite.layout,
      save: (layout) => api.request({ type: 'site-layout', layout }).catch(() => {}),
      activate: unlockAudio,
    });
  }

  async function loadAvatar(selection) {
    const revision = ++avatarRevision;
    try {
      const nextConfig = await api.request({ type: 'config' });
      if (revision !== avatarRevision) return;
      if (selection && !nextConfig.characters.some(({ id }) => id === selection)) {
        throw new Error('已选形象不可用，请在扩展中重新选择。');
      }
      const nextId = selection || nextConfig.characters[0]?.id || null;
      const picture = await api.request({ type: 'portrait', id: nextId });
      const decoded = Uint8Array.from(atob(picture.base64), (character) => character.charCodeAt(0));
      const frame = await createImageBitmap(new Blob([decoded], { type: picture.type }));
      if (revision !== avatarRevision) {
        frame.close();
        return;
      }
      avatar.setPortraitFrame(frame);
      config = nextConfig;
      characterId = nextId;
      syncPreview();
    } catch (error) {
      if (revision !== avatarRevision) return;
      avatarError = error.message || '数字人暂不可用。';
      if (activeSite && !activeSite.hidden && !activeSite.paused) setStatus(avatarError);
    }
  }

  function unlockAudio() {
    if (needsAudio && session && !host.hidden) playWithAudio();
  }

  function playWithAudio() {
    const current = session;
    video.muted = false;
    video.play().then(() => {
      if (session !== current || !needsAudio) return;
      needsAudio = false;
      setStatus(queue.length ? '正在播报 Agent 回复' : '等待新回答');
    }, () => {
      if (session !== current) return;
      video.muted = true;
      video.play().catch(() => {});
      needsAudio = true;
      setStatus('点击网页里的数字人开启声音');
    });
  }

  function openPreview() {
    if (session) return;
    video.muted = true;
    const next = new PreviewSession(video, characterId, (event) => mediaEvent(next, event), () => api.connect());
    session = next;
    next.open().catch((error) => mediaEvent(next, { type: 'connection-error', message: error.message }));
  }

  function syncPreview() {
    if (!stopWatching || !config) return;
    if (!document.hidden) {
      openPreview();
    } else if (session && !queue.length && !playing) {
      const audioBlocked = needsAudio;
      stopMedia();
      if (audioBlocked) setStatus('等待新回答');
    }
  }

  async function queueReply({ id, text, done, cancelled }) {
    if (!stopWatching) return;
    const watch = stopWatching;
    await setup;
    if (watch !== stopWatching || !config) return;
    text = filterScriptText(text).trim();
    let reply = queue.find((item) => item.id === id);
    if (cancelled) {
      if (!reply) return;
      reply.pending = '';
      reply.done = true;
      reply.cancelled = true;
    } else {
      if (!reply) {
        if (!text) return;
        reply = { id, pending: '', done: false, cancelled: false };
        queue.push(reply);
      }
      if (text) reply.pending = reply.pending ? reply.pending + '\n' + text : text;
      reply.done = Boolean(done);
    }
    pump();
  }

  function pump() {
    if (!stopWatching) return;
    const active = queue[0];
    if (playing) {
      if (active?.cancelled && !active.cancelling) {
        active.cancelling = true;
        if (session?.continuous) session.cancel();
      } else if (active?.streaming && !active.finished && !active.cancelling) {
        for (const part of splitReply(active.pending, config.maxText || 3000)) session.append(part);
        active.pending = '';
        if (active.done) {
          active.finished = true;
          session.finish();
        }
      }
      return;
    }
    while (queue[0]?.done && !queue[0].pending) {
      const reply = queue.shift();
      if (!reply.cancelled) setStatus('已播报 ' + (++spoken) + ' 条新回复');
    }
    const reply = queue[0];
    if (!reply?.pending) {
      if (!reply && document.hidden) syncPreview();
      return;
    }
    if (!session?.connected) {
      setStatus('正在连接数字人');
      openPreview();
    } else if (!session.speaking) {
      const speaker = config.speakers.includes(prefs.voice) ? prefs.voice : config.speakers[0];
      const [text, ...rest] = splitReply(reply.pending, config.maxText || 3000);
      reply.pending = rest.join('\n');
      playing = true;
      if (video.muted && !needsAudio) playWithAudio();
      reply.streaming = Boolean(session.continuous && (!reply.done || rest.length));
      reply.finished = false;
      session.speak({ text, speaker, language: 'Auto' }, reply.streaming);
      if (reply.streaming) pump();
      if (!needsAudio) setStatus('正在播报 Agent 回复');
    }
  }

  function mediaEvent(current, event) {
    if (session !== current) return;
    if (event.type === 'status' && event.stage === 'preview') pump();
    if (event.type === 'done' || event.type === 'cancelled') {
      if (queue[0]) queue[0].streaming = false;
      playing = false;
      pump();
    }
    if (event.type === 'autoplay-blocked') {
      needsAudio = true;
      setStatus('点击网页里的数字人开启声音');
    }
    if (event.type === 'error' || event.type === 'connection-error') {
      stopMedia();
      setStatus(event.message || '口播连接已断开。');
    }
  }

  function stopReplies() {
    const stop = stopWatching;
    stopWatching = undefined;
    stop();
    stopMedia();
  }

  function stopMedia() {
    queue = [];
    playing = false;
    needsAudio = false;
    const old = session;
    session = undefined;
    old?.close();
    avatar?.showPortrait();
  }

  globalThis[marker] = scan;
  const observer = new MutationObserver(scan);
  observer.observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener('visibilitychange', syncPreview);
  api.subscribe(refreshSettings);
  api.onStatus(state);
  refreshSettings();
  scan();
}
