export class PreviewSession {
  constructor(video, characterId, report, connect = (url) => new WebSocket(url)) {
    this.video = video;
    this.report = report;
    this.connect = connect;
    this.characterId = characterId;
    this.connection = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
    this.abort = new AbortController();
    this.media = new MediaStream();
    this.messages = Promise.resolve();
    this.closed = false;
    this.connected = false;
    this.speaking = false;
    this.pendingSpeech = null;
  }

  async open() {
    const connection = this.connection;
    const signal = this.abort.signal;
    this.video.srcObject = this.media;
    this.video.hidden = false;
    this.video.addEventListener('playing', () => this.report({ type: 'video-playing' }), { signal });
    this.video.play().catch((failure) => {
      if (!this.closed && failure.name === 'NotAllowedError') {
        this.report({ type: 'autoplay-blocked' });
      }
    });
    connection.addEventListener('track', ({ track }) => this.media.addTrack(track), { signal });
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
    const socket = this.socket = this.connect(url);
    socket.addEventListener('open', () => {
      socket.send(JSON.stringify({
        type: 'offer',
        sdp: connection.localDescription.sdp,
        character_id: this.characterId,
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

  async receive(data) {
    if (this.closed) return;
    const event = JSON.parse(data);
    if (event.type === 'answer') {
      await this.connection.setRemoteDescription({ type: 'answer', sdp: event.sdp });
      return;
    }
    const initialPreview = event.type === 'status' && event.stage === 'preview' && !this.connected;
    if (initialPreview) {
      this.connected = true;
      this.speaking = false;
    }
    if (event.stage === 'synthesizing' || event.stage === 'generating' || event.stage === 'playing') {
      this.speaking = true;
    }
    if (event.type === 'done' || event.type === 'error') this.speaking = false;
    if (event.type === 'error' && !this.connected) {
      this.fail(event.message);
      return;
    }
    if (initialPreview && this.pendingSpeech) {
      const request = this.pendingSpeech;
      this.pendingSpeech = null;
      this.speak(request);
    }
    this.report(event);
  }

  speak(request) {
    if (this.closed || this.speaking) return;
    this.speaking = true;
    if (this.connected) {
      this.socket.send(JSON.stringify({ type: 'speak', request }));
    } else {
      this.pendingSpeech = request;
    }
    this.report({ type: 'controls' });
  }

  cancel() {
    if (this.connected && this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'cancel' }));
    }
    this.pendingSpeech = null;
    this.speaking = false;
    this.report({ type: 'controls' });
  }

  fail(message) {
    this.report({ type: 'connection-error', message });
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
    this.video.controls = false;
    this.video.pause();
    this.video.srcObject = null;
    this.video.hidden = true;
    this.connection.close();
  }
}
