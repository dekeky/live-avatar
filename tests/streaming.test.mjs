import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { PreviewSession } from '../web/media/preview-session.js';

test('old servers receive plain speech, new ones receive continuous speech', async () => {
  const session = Object.create(PreviewSession.prototype);
  const sent = [];
  Object.assign(session, { report() {}, socket: { send: x => sent.push(JSON.parse(x)) } });
  await session.receive(JSON.stringify({type: 'status', stage: 'preview'}));
  session.speak({text: '单段'}, true);
  assert.deepEqual(sent[0], {type: 'speak', request: {text: '单段'}});
  await session.receive(JSON.stringify({type: 'done'}));
  await session.receive(JSON.stringify({type: 'meta', continuous: true}));
  session.speak({text: '第一段'}, true);
  session.append('第二段');
  session.append('🤗');
  session.finish();
  assert.deepEqual(sent.slice(1), [
    {type: 'speak', request: {text: '第一段'}, continuous: true},
    {type: 'append', text: '第二段'}, {type: 'finish'},
  ]);
  await session.receive(JSON.stringify({type: 'cancelled'}));
  assert.equal(session.speaking, false);
});

function mockWidget(continuous) {
  const calls = [];
  let reply, current;
  const node = {
    attachShadow: () => node, getElementById: () => node, append() {},
    play: async () => {}, addEventListener() {}, remove() {},
  };
  const context = {
    CSSStyleSheet: class { replaceSync() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    WebAvatar: class { setPortraitFrame() {} },
    PreviewSession: class {
      constructor(video, id, report) {
        this.connected = true;
        this.continuous = continuous;
        this.report = report;
        current = this;
      }
      async open() {}
      speak(request, stream) { this.speaking = true; calls.push(['speak', request.text, stream]); }
      append(text) { calls.push(['append', text]); }
      finish() { calls.push(['finish']); }
      cancel() { calls.push(['cancel']); }
    },
    watchReplies: (doc, adapter, push) => { reply = push; return () => {}; },
    detectConversation: () => ({name: 'ChatGPT'}),
    filterScriptText: x => x || '',
    document: {...node, documentElement: node, createElement: () => node},
    location: {origin: 'https://chatgpt.com'},
    mountAvatarLayout() {}, Blob, atob, createImageBitmap: async () => ({}),
  };
  const script = readFileSync(new URL('../browser-extension/widget.js', import.meta.url), 'utf8');
  runInNewContext(script.replace(/^import .*;$/gm, '').replace('export function', 'function'), context);
  context.startAgentWidget({
    report() {}, subscribe() {}, onStatus() {},
    async request({type}) {
      return ({
        settings: { sites: [{origin: context.location.origin}] },
        config: { speakers: ['Vivian'], maxText: 3000, characters: [] },
        portrait: {base64: '', type: 'image/png'},
      })[type];
    },
  });
  return {
    calls,
    reply: async data => {
      await new Promise(resolve => setImmediate(resolve));
      await reply({ id: 1, ...data });
    },
    done() { current.speaking = false; current.report({type: 'done'}); },
  };
}

test('widget adds sentences immediately and finishes once', async () => {
  const w = mockWidget(true);
  await w.reply({text: '一'});
  await w.reply({text: '二'});
  await w.reply({text: '', done: true});
  w.done();
  assert.deepEqual(w.calls, [['speak', '一', true], ['append', '二'], ['finish']]);
});

test('legacy server keeps the second sentence until first playback finishes', async () => {
  const w = mockWidget(false);
  await w.reply({text: '一'});
  await w.reply({text: '二', done: true});
  assert.equal(w.calls.length, 1);
  w.done();
  assert.deepEqual(w.calls, [['speak', '一', false], ['speak', '二', false]]);
});

test('widget cancels a live turn without sending finish', async () => {
  const w = mockWidget(true);
  await w.reply({text: '一'});
  await w.reply({cancelled: true});
  assert.deepEqual(w.calls, [['speak', '一', true], ['cancel']]);
});
