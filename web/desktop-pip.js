function hasGreenBackdrop(portrait) {
  const size = 24;
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = size;
  const context = canvas.getContext('2d', { willReadFrequently: true });
  context.drawImage(portrait, 0, 0, size, size);
  const { data } = context.getImageData(0, 0, size, size);
  let green = 0;
  let edge = 0;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      if (y >= 3 && x >= 3 && x < size - 3) continue;
      const i = (y * size + x) * 4;
      if (data[i + 1] - Math.max(data[i], data[i + 2]) >= 15) green++;
      edge++;
    }
  }
  return green * 5 >= edge * 3;
}

export class DesktopPreview {
  constructor(button, video, message, connectPreview) {
    this.button = button;
    this.video = video;
    this.message = message;
    this.connectPreview = connectPreview;
    this.supported = document.pictureInPictureEnabled
      && typeof video.requestPictureInPicture === 'function'
      && typeof window.MediaStreamTrackProcessor === 'function'
      && typeof window.MediaStreamTrackGenerator === 'function'
      && typeof window.OffscreenCanvas === 'function'
      && typeof window.VideoFrame === 'function';
    if (!this.supported) {
      this.show('请用桌面版 Chrome 或 Edge 打开画中画。');
      return;
    }

    this.worker = new Worker(new URL('./chroma-worker.js', import.meta.url), { type: 'module' });
    this.worker.addEventListener('error', () => this.fail());
    this.worker.addEventListener('message', (event) => {
      if (event.data === 'error') this.fail();
    });
    this.output = new MediaStreamTrackGenerator({ kind: 'video' });
    const writable = this.output.writable;
    this.worker.postMessage({ output: writable }, [writable]);
    this.video.srcObject = new MediaStream([this.output]);
    this.video.play().catch(() => {});
    this.video.addEventListener('loadedmetadata', () => this.updateButton());
    for (const event of ['enterpictureinpicture', 'leavepictureinpicture']) {
      this.video.addEventListener(event, () => {
        this.updateTrack();
        this.updateButton();
      });
    }
    this.button.addEventListener('click', () => this.toggle());
    window.addEventListener('pagehide', (event) => {
      if (!event.persisted) this.dispose();
    });
  }

  get active() {
    return document.pictureInPictureElement === this.video;
  }

  show(text = '') {
    this.message.textContent = text;
    this.message.hidden = !text;
  }

  updateButton() {
    this.button.disabled = !this.supported || this.toggling
      || (!this.active && (!this.posterReady || this.video.readyState < HTMLMediaElement.HAVE_METADATA));
    this.button.setAttribute('aria-pressed', String(this.active));
    this.button.textContent = this.active ? '关闭浏览器画中画' : '浏览器画中画';
  }

  async setPoster(url) {
    if (!this.supported) return;
    this.loading?.abort();
    this.posterReady = false;
    this.updateTrack();
    this.updateButton();
    this.show();
    if (!url) {
      this.onMissingBackdrop('请先选择一个已上传的绿幕形象。');
      return;
    }

    const loading = this.loading = new AbortController();
    try {
      const response = await fetch(url, { signal: loading.signal });
      if (!response.ok) throw new Error('预览图不可用');
      const poster = await createImageBitmap(await response.blob());
      if (loading.signal.aborted) {
        poster.close();
        return;
      }
      if (!hasGreenBackdrop(poster)) {
        poster.close();
        this.onMissingBackdrop('请为桌面形象选择绿幕素材。');
        return;
      }
      this.worker.postMessage({ poster }, [poster]);
      this.posterReady = true;
      this.updateTrack();
      this.updateButton();
    } catch {
      if (!loading.signal.aborted) this.onMissingBackdrop('形象预览加载失败，请重新选择形象。');
    }
  }

  onMissingBackdrop(message) {
    this.show(message);
    if (this.active) document.exitPictureInPicture().catch(() => {});
  }

  setTrack(videoTrack) {
    this.track = videoTrack;
    this.updateTrack();
  }

  updateTrack() {
    if (!this.worker) return;
    const track = this.active && this.posterReady && this.track?.readyState === 'live' ? this.track : null;
    if (track === this.processingTrack) return;
    this.processingTrack = track;
    try {
      if (track) {
        const { readable } = new MediaStreamTrackProcessor({ track, maxBufferSize: 2 });
        this.worker.postMessage({ input: readable }, [readable]);
      } else {
        this.worker.postMessage({ input: null });
      }
    } catch {
      this.fail();
    }
  }

  async toggle() {
    if (this.button.disabled) return;
    this.toggling = true;
    this.updateButton();
    this.show();
    try {
      if (this.active) {
        await document.exitPictureInPicture();
      } else {
        await this.video.requestPictureInPicture();
        this.connectPreview();
      }
    } catch {
      this.show('无法切换桌面形象，请重试。');
    } finally {
      this.toggling = false;
      this.updateButton();
    }
  }

  fail() {
    if (this.active) document.exitPictureInPicture().catch(() => {});
    this.dispose();
    this.supported = false;
    this.show('桌面画面处理失败，请刷新页面重试。');
    this.updateButton();
  }

  dispose() {
    this.loading?.abort();
    this.worker?.terminate();
    this.worker = null;
    this.output?.stop();
    this.video.srcObject = null;
  }
}
