import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';
import { createContext, runInContext } from 'node:vm';

const studioSource = readFileSync(new URL('../web/studio.js', import.meta.url), 'utf8');
let currentStudio;
afterEach(() => {
  currentStudio?.close();
  currentStudio = undefined;
});

function classList() {
  const names = new Set();
  return {
    add: (...items) => items.forEach((item) => names.add(item)),
    remove: (...items) => items.forEach((item) => names.delete(item)),
    toggle: (item, force) => {
      if (force === true) names.add(item);
      else if (force === false) names.delete(item);
      else if (names.has(item)) names.delete(item);
      else names.add(item);
    },
    contains: (item) => names.has(item),
  };
}

function makeEl(id, extras = {}) {
  const listeners = new Map();
  const el = {
    id,
    value: extras.value ?? '',
    disabled: Boolean(extras.disabled),
    hidden: Boolean(extras.hidden),
    textContent: extras.textContent ?? '',
    maxLength: extras.maxLength ?? 3000,
    files: [],
    dataset: {},
    style: {},
    options: [],
    children: [],
    classList: classList(),
    addEventListener(type, handler) {
      const list = listeners.get(type) || [];
      list.push(handler);
      listeners.set(type, list);
    },
    removeEventListener() {},
    dispatchEvent(event) {
      event.target = el;
      for (const handler of listeners.get(event.type) || []) handler(event);
      return true;
    },
    querySelector(selector) {
      if (selector === 'b') return el._label || (el._label = makeEl(`${id}-label`));
      return null;
    },
    querySelectorAll() { return []; },
    replaceChildren(...nodes) { el.options = []; el.children = nodes; },
    add(option) {
      el.options.push(option);
      if (!el.value) el.value = option.value;
    },
    append(...nodes) { el.children.push(...nodes); },
    setAttribute() {},
    removeAttribute() {},
    pause() {},
    play: async () => {},
    click() { el.dispatchEvent({ type: 'click', preventDefault() {} }); },
    requestSubmit() { el.dispatchEvent({ type: 'submit', preventDefault() {} }); },
    close() {},
    ...extras,
  };
  return el;
}

async function loadStudio() {
  const ids = [
    'script-form', 'script', 'script-file', 'import-script', 'speaker', 'language', 'speed',
    'speed-value', 'character', 'video', 'viewport', 'placeholder', 'start', 'stop', 'status',
    'clock', 'error', 'frame-rate', 'character-count', 'character-picks', 'character-label',
    'portrait-stage', 'zoom', 'zoom-value', 'zoom-out', 'zoom-in', 'mode', 'desktop-toggle',
    'desktop-message', 'browser-pip-message', 'desktop-video', 'desktop-setup', 'browser-pip-toggle',
  ];
  const elements = Object.fromEntries(ids.map((id) => [id, makeEl(id)]));
  elements.script.value = '原文稿';
  elements.script.maxLength = 3000;
  elements.start.disabled = true;
  elements.stop.disabled = true;
  elements.speaker.disabled = true;
  elements.language.disabled = true;
  elements.speed.disabled = true;
  elements.character.disabled = true;
  elements['import-script'].disabled = true;
  elements.speed.value = '1';
  elements.status.querySelector = () => elements.status._label || (elements.status._label = makeEl('status-label'));

  const sent = [];
  let socket;
  class FakeWebSocket {
    static OPEN = 1;
    constructor() {
      this.readyState = 0;
      this.listeners = new Map();
      socket = this;
      queueMicrotask(() => {
        this.readyState = FakeWebSocket.OPEN;
        this.dispatch('open', {});
      });
    }
    addEventListener(type, handler) {
      const list = this.listeners.get(type) || [];
      list.push(handler);
      this.listeners.set(type, list);
    }
    dispatch(type, event) {
      for (const handler of this.listeners.get(type) || []) handler(event);
    }
    send(data) { sent.push(JSON.parse(data)); }
    close() { this.readyState = 3; }
    receive(payload) { this.dispatch('message', { data: JSON.stringify(payload) }); }
  }

  class FakePeer {
    constructor() {
      this.iceGatheringState = 'complete';
      this.localDescription = { sdp: 'v=0' };
      this.connectionState = 'connected';
    }
    addEventListener() {}
    removeEventListener() {}
    addTransceiver() {}
    async createOffer() { return { type: 'offer', sdp: 'v=0' }; }
    async setLocalDescription() {}
    async setRemoteDescription() {}
    async getStats() { return new Map(); }
    close() {}
  }

  const document = {
    hidden: false,
    currentScript: { src: 'https://studio.test/static/studio.js' },
    getElementById: (id) => elements[id] || null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag),
    createTextNode: (text) => ({ text }),
  };

  const context = createContext({
    console,
    document,
    location: { href: 'https://studio.test/', protocol: 'https:', host: 'studio.test' },
    localStorage: { store: {}, getItem(key) { return this.store[key] ?? null; }, setItem(key, value) { this.store[key] = String(value); } },
    fetch: async (url) => {
      const path = String(url);
      if (path.includes('/api/config')) {
        return {
          ok: true,
          json: async () => ({
            speakers: ['Vivian'], languages: ['Auto'], minSpeed: 0.5, maxSpeed: 2, defaultSpeed: 1,
            maxText: 3000, desktopOverlay: false,
          }),
        };
      }
      if (path.includes('/api/characters')) {
        return {
          ok: true,
          json: async () => ({
            characters: [{ id: 'c1', name: '讲解员', crop: { x: 1, y: 1, size: 8 }, portraitUrl: '/p.jpg' }],
          }),
        };
      }
      return { ok: false, json: async () => ({}) };
    },
    RTCPeerConnection: FakePeer,
    MediaStream: class { addTrack() {} getVideoTracks() { return []; } },
    WebSocket: FakeWebSocket,
    URL,
    Event: class { constructor(type) { this.type = type; } },
    Option: class { constructor(text, value) { this.text = text; this.value = value; } },
    AbortController,
    crypto: { getRandomValues(bytes) { bytes.fill(1); return bytes; } },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    queueMicrotask,
    performance,
  });
  context.globalThis = context;
  runInContext(studioSource, context);

  const started = Date.now();
  while (!elements.character.value) {
    if (Date.now() - started > 1000) throw new Error('studio config did not load');
    await new Promise((resolve) => setTimeout(resolve, 10));
  }

  return {
    elements,
    sent,
    context,
    session: () => runInContext('session', context),
    socket: () => socket,
    close() {
      runInContext('session?.close()', context);
    },
    async becomeSpeaking(text = '原文稿') {
      elements.script.value = text;
      elements.script.dispatchEvent({ type: 'input' });
      elements['script-form'].requestSubmit();
      const waitStart = Date.now();
      while (!socket || socket.readyState !== FakeWebSocket.OPEN) {
        if (Date.now() - waitStart > 1000) throw new Error('preview socket did not open');
        await new Promise((resolve) => setTimeout(resolve, 10));
      }
      socket.receive({ type: 'answer', sdp: 'v=0' });
      socket.receive({ type: 'meta', fps: 25, sampleRate: 16000, continuous: true, cancelAck: true });
      socket.receive({ type: 'status', stage: 'preview' });
      await new Promise((resolve) => setTimeout(resolve, 20));
      socket.receive({ type: 'status', stage: 'synthesizing' });
      socket.receive({ type: 'status', stage: 'playing' });
      await new Promise((resolve) => setTimeout(resolve, 20));
    },
  };
}

test('speaking studio can submit a new script without cancelling first', async () => {
  const studio = currentStudio = await loadStudio();
  await studio.becomeSpeaking('原文稿');
  const { start, speaker, character, script } = studio.elements;
  const importScript = studio.elements['import-script'];
  assert.equal(start.disabled, false);
  script.value = '新文稿';
  script.dispatchEvent({ type: 'input' });
  studio.elements['script-form'].requestSubmit();
  assert.deepEqual(studio.sent.at(-1), {
    type: 'speak',
    request: { text: '新文稿', speaker: 'Vivian', language: 'Auto', speed: 1 },
  });
  assert.equal(studio.session().cancelling, undefined);
  assert.equal(speaker.disabled, true);
  assert.equal(character.disabled, true);
  assert.equal(importScript.disabled, false);
  studio.close();
});

test('speaking studio keeps start disabled for an empty script', async () => {
  const studio = currentStudio = await loadStudio();
  await studio.becomeSpeaking('原文稿');
  studio.elements.script.value = '   ';
  studio.elements.script.dispatchEvent({ type: 'input' });
  assert.equal(studio.elements.start.disabled, true);
  studio.close();
});

test('stop keeps start disabled until cancel acknowledgement', async () => {
  const studio = currentStudio = await loadStudio();
  await studio.becomeSpeaking('原文稿');
  studio.elements.stop.dispatchEvent({ type: 'click', preventDefault() {} });
  assert.equal(studio.session().cancelling, true);
  assert.equal(studio.elements.start.disabled, true);
  studio.elements['script-form'].requestSubmit();
  assert.equal(studio.sent.filter((item) => item.type === 'speak').length, 1);
  studio.close();
});

test('resubmitting the same script during speech starts a new speak', async () => {
  const studio = currentStudio = await loadStudio();
  await studio.becomeSpeaking('原文稿');
  studio.elements['script-form'].requestSubmit();
  const speaks = studio.sent.filter((item) => item.type === 'speak');
  assert.equal(speaks.length, 2);
  assert.equal(speaks.at(-1).request.text, '原文稿');
  studio.close();
});

test('ctrl-enter during speech submits the interrupt', async () => {
  const studio = currentStudio = await loadStudio();
  await studio.becomeSpeaking('原文稿');
  studio.elements.script.value = '插话文稿';
  studio.elements.script.dispatchEvent({ type: 'input' });
  studio.elements.script.dispatchEvent({
    type: 'keydown', key: 'Enter', ctrlKey: true, metaKey: false, isComposing: false, preventDefault() {},
  });
  assert.equal(studio.sent.filter((item) => item.type === 'speak').at(-1).request.text, '插话文稿');
  studio.close();
});
