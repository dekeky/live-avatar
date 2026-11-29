import { startAgentWidget } from './widget.js';

class RelaySocket extends EventTarget {
  constructor() {
    super();
    this.readyState = WebSocket.CONNECTING;
    this.port = chrome.runtime.connect({ name: 'agent-avatar-media' });
    this.heartbeat = setInterval(() => {
      try { this.port.postMessage({ type: 'ping' }); } catch { clearInterval(this.heartbeat); }
    }, 15_000);
    this.port.onMessage.addListener((message) => {
      if (message.event === 'open') {
        this.readyState = WebSocket.OPEN;
        this.dispatchEvent(new Event('open'));
      } else if (message.event === 'message') {
        this.dispatchEvent(new MessageEvent('message', { data: message.data }));
      } else if (message.event === 'error') {
        this.dispatchEvent(new Event('error'));
      } else if (message.event === 'close') {
        this.finish();
      }
    });
    this.port.onDisconnect.addListener(() => this.finish());
  }

  send(data) {
    if (this.readyState !== WebSocket.OPEN) throw new Error('口播连接尚未建立。');
    this.port.postMessage({ type: 'send', data });
  }

  close() {
    if (this.readyState === WebSocket.CLOSED) return;
    this.finish();
    this.port.disconnect();
  }

  finish() {
    clearInterval(this.heartbeat);
    if (this.readyState !== WebSocket.CLOSED) {
      this.readyState = WebSocket.CLOSED;
      this.dispatchEvent(new Event('close'));
    }
  }
}

startAgentWidget({
  async request(data) {
    const result = await chrome.runtime.sendMessage(data);
    if (!result?.ok) throw new Error(result?.message || '扩展暂时不可用。');
    return result.value;
  },
  subscribe(callback) {
    const listener = (changes, area) => {
      if (area === 'local' && (changes.agentSites || changes.agentVoice || changes.agentCharacterId)) callback();
    };
    chrome.storage.onChanged.addListener(listener);
  },
  onStatus(read) {
    chrome.runtime.onMessage.addListener((data, sender, respond) => {
      if (sender.id === chrome.runtime.id && data?.type === 'read-widget-state') respond(read());
    });
  },
  report(state) {
    chrome.runtime.sendMessage({ type: 'widget-state', state }).catch(() => {});
  },
  connect: () => new RelaySocket(),
});
