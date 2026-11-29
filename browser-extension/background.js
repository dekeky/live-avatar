import { DEFAULT_VOICE, VOICES } from './voices.js';
import { cleanAvatarLayout } from './avatar-layout.js';

const avatarOrigin = 'https://117.50.185.158';
const signalURL = 'wss://117.50.185.158/ws/agent-avatar';
const storageKey = 'agentSites';
const voiceKey = 'agentVoice';
const characterKey = 'agentCharacterId';
const automaticOrigins = new Set(['https://finclaw.chat', 'https://chatgpt.com', 'https://chat.deepseek.com']);
let writes = Promise.resolve();

chrome.runtime.onInstalled.addListener(({ reason }) => {
  if (reason === 'install') {
    chrome.tabs.create({ url: chrome.runtime.getURL('welcome.html') }).catch(() => {});
  }
});

function supported(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password;
  } catch {
    return false;
  }
}

function cleanSite(input) {
  if (!supported(input?.url)) throw new Error('请输入 HTTPS 网页地址。');
  const url = new URL(input.url);
  url.search = '';
  url.hash = '';
  return { origin: url.origin, url: url.href, label: String(input.label ?? '').trim().slice(0, 48) || url.hostname };
}

async function getSites() {
  const data = await chrome.storage.local.get(storageKey);
  return Array.isArray(data[storageKey]) ? data[storageKey] : [];
}

async function settings() {
  const [sites, data] = await Promise.all([getSites(), chrome.storage.local.get([voiceKey, characterKey])]);
  return {
    sites,
    voice: VOICES.some((voice) => voice.id === data[voiceKey]) ? data[voiceKey] : DEFAULT_VOICE,
    characterId: isCharacterId(data[characterKey]) ? data[characterKey] : null,
  };
}

function registrationId(origin) {
  return 'agent-' + btoa(origin).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
}

async function forgetAutomaticSite(origin) {
  if (!supported(origin) || automaticOrigins.has(origin)) return;
  const ids = [registrationId(origin)];
  const registered = await chrome.scripting.getRegisteredContentScripts({ ids });
  if (registered.length) {
    await chrome.scripting.unregisterContentScripts({ ids });
    await chrome.permissions.remove({ origins: [origin + '/*'] });
  }
}

async function registerSite(url) {
  if (automaticOrigins.has(url.origin) || url.port) return;
  const pattern = url.origin + '/*';
  if (!(await chrome.permissions.contains({ origins: [pattern] }))) throw new Error('请先授权访问这个网站。');
  const id = registrationId(url.origin);
  const find = () => chrome.scripting.getRegisteredContentScripts({ ids: [id] });
  if (!(await find()).length) {
    try {
      await chrome.scripting.registerContentScripts([{ id, matches: [pattern], js: ['content.js'], runAt: 'document_idle' }]);
    } catch (error) {
      if (!(await find()).length) throw error;
    }
  }
}

async function probePage(data) {
  if (!supported(data.url) || !Number.isInteger(data.tabId)) throw new Error('请先打开 HTTPS 问答网页。');
  const url = new URL(data.url);
  const tab = await chrome.tabs.get(data.tabId);
  if (!supported(tab.url) || new URL(tab.url).origin !== url.origin) throw new Error('当前网页已切换，请重新打开扩展。');
  await registerSite(url);
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['content.js'] });
}

function changeSites(operation, data) {
  const next = writes.then(async () => {
    let sites = await getSites();
    let removed;
    if (operation === 'save') {
      const site = cleanSite(data.site);
      await registerSite(new URL(site.url));
      const saved = sites.find((item) => item.origin === (data.previous || site.origin));
      if (saved?.paused) site.paused = true;
      if (saved?.hidden) site.hidden = true;
      if (saved?.layout) site.layout = saved.layout;
      sites = sites.filter((item) => item.origin !== site.origin && item.origin !== data.previous);
      sites.push(site);
      if (data.previous && data.previous !== site.origin) removed = data.previous;
    } else if (operation === 'state') {
      if (!['paused', 'hidden'].includes(data.field)) throw new Error('无法更新网站状态。');
      sites = sites.map((site) => site.origin === data.origin ? { ...site, [data.field]: data.value === true } : site);
    } else if (operation === 'layout') {
      const layout = cleanAvatarLayout(data.layout);
      if (!layout || !sites.some((site) => site.origin === data.origin)) return sites;
      sites = sites.map((site) => site.origin === data.origin ? { ...site, layout } : site);
    } else {
      sites = sites.filter((item) => item.origin !== data.origin);
      removed = data.origin;
    }
    await chrome.storage.local.set({ [storageKey]: sites });
    if (removed) await forgetAutomaticSite(removed).catch(() => {});
    return sites;
  });
  writes = next.catch(() => {});
  return next;
}

async function setVoice(id) {
  if (!VOICES.some((voice) => voice.id === id)) throw new Error('该音色暂不可用。');
  await chrome.storage.local.set({ [voiceKey]: id });
}

async function getResource(path) {
  const response = await fetch(new URL(path, avatarOrigin), { credentials: 'omit', cache: 'no-store' });
  if (!response.ok) throw new Error('数字人服务暂时不可用。');
  return response;
}

function isCharacterId(id) {
  return typeof id === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(id);
}

async function readyCharacters() {
  const catalog = await (await getResource('/api/characters')).json();
  return catalog.characters.filter((item) => item.crop).map(({ id, name }) => ({ id, name }));
}

async function setCharacter(id) {
  if (id !== null && (!isCharacterId(id) || !(await readyCharacters()).some((item) => item.id === id))) {
    throw new Error('该形象不可用。请重新打开扩展并选择一个可用形象。');
  }
  await chrome.storage.local.set({ [characterKey]: id });
}

async function configuration() {
  const [config, characters] = await Promise.all([getResource('/api/config').then((response) => response.json()), readyCharacters()]);
  return {
    maxText: config.maxText,
    speakers: config.speakers,
    characters,
  };
}

async function portrait(id) {
  if (id != null && !isCharacterId(id)) throw new Error('形象不可用。');
  const response = await getResource(id ? '/api/characters/' + id + '/portrait' : '/api/portrait');
  const data = new Uint8Array(await response.arrayBuffer());
  if (data.length > 5 * 1024 * 1024) throw new Error('形象预览太大。');
  let bytes = '';
  for (let i = 0; i < data.length; i += 16_384) {
    bytes += String.fromCharCode(...data.subarray(i, i + 16_384));
  }
  return { base64: btoa(bytes), type: response.headers.get('Content-Type') || 'image/jpeg' };
}

chrome.runtime.onMessage.addListener((data, sender, respond) => {
  if (sender.id !== chrome.runtime.id || !data || typeof data !== 'object') return;
  const panel = sender.url === chrome.runtime.getURL('management.html');
  const tab = supported(sender.url) && sender.tab?.id;
  if (!panel && !tab) return;
  let result;
  if (data.type === 'settings') result = settings();
  else if (panel && data.type === 'save-site') result = changeSites('save', data);
  else if (panel && data.type === 'remove-site') result = changeSites('remove', data);
  else if (panel && data.type === 'site-state') result = changeSites('state', data);
  else if (panel && data.type === 'voice') result = setVoice(data.id);
  else if (panel && data.type === 'characters') result = readyCharacters();
  else if (panel && data.type === 'character') result = setCharacter(data.id);
  else if (panel && data.type === 'probe-page') result = probePage(data);
  else if (tab && data.type === 'config') result = configuration();
  else if (tab && data.type === 'portrait') result = portrait(data.id);
  else if (tab && data.type === 'site-layout') result = changeSites('layout', {
    origin: new URL(sender.url).origin,
    layout: data.layout,
  });
  else if (tab && data.type === 'widget-state') {
    const state = data.state || {};
    const badge = state.needsAudio ? '!' : state.found && !state.joined ? '+' : '';
    result = chrome.action.setBadgeText({ tabId: tab, text: badge });
  } else return;
  result.then((value) => respond({ ok: true, value }), (error) => respond({ ok: false, message: error.message }));
  return true;
});

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== 'agent-avatar-media' || port.sender?.id !== chrome.runtime.id || !supported(port.sender.url)) return;
  const origin = new URL(port.sender.url).origin;
  let connected = true;
  let socket;
  function notify(message) {
    if (connected) {
      try { port.postMessage(message); } catch { /* The tab may have closed. */ }
    }
  }
  port.onDisconnect.addListener(() => {
    connected = false;
    socket?.close();
  });
  port.onMessage.addListener((message) => {
    if (message.type === 'send' && socket?.readyState === WebSocket.OPEN && typeof message.data === 'string') {
      socket.send(message.data);
    }
  });
  getSites().then((sites) => {
    if (!connected) return;
    if (!sites.some((site) => site.origin === origin && !site.paused && !site.hidden)) {
      notify({ event: 'error' });
      return;
    }
    socket = new WebSocket(signalURL);
    socket.onopen = () => notify({ event: 'open' });
    socket.onmessage = (event) => notify({ event: 'message', data: event.data });
    socket.onerror = () => notify({ event: 'error' });
    socket.onclose = () => notify({ event: 'close' });
  }).catch(() => notify({ event: 'error' }));
});
