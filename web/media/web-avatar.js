import { hasGreenBackdrop, keyGreen } from './chroma-key.js';

const maxFrameSide = 1920;

export class WebAvatar {
  constructor(video, { root = document, background = false, onFrame } = {}) {
    this.background = background;
    this.onFrame = onFrame;
    this.video = video;
    this.panel = root.getElementById('web-avatar');
    this.canvas = root.getElementById('avatar-frame');
    this.button = root.getElementById('avatar-toggle');
    this.context = this.canvas.getContext('2d', { willReadFrequently: true });
    this.sample = document.createElement('canvas');
    this.sample.width = this.sample.height = 24;
    this.probe = this.sample.getContext('2d', { willReadFrequently: true });
    this.enabled = Boolean(this.context);
    this.hasFrame = false;
    this.renderedAt = -Infinity;

    this.button?.addEventListener('click', () => {
      this.enabled = !this.enabled;
      this.updateVisibility();
      if (this.enabled) this.queueFrame();
      else this.stopFrames();
    });
    this.video.addEventListener('loadeddata', () => this.queueFrame());
    this.video.addEventListener('playing', () => this.queueFrame());
  }

  setPortrait(url) {
    if (url === this.portraitUrl || !this.context) return;
    this.portraitUrl = url;
    this.portrait = null;
    const image = new Image();
    image.onload = () => {
      if (url !== this.portraitUrl) return;
      this.portrait = image;
      if (this.video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) this.showPortrait();
    };
    image.onerror = () => {
      if (url === this.portraitUrl && this.video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) this.showPortrait();
    };
    image.src = url;
  }

  setPortraitFrame(frame) {
    this.portrait?.close?.();
    this.portrait = frame;
    if (this.video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) this.showPortrait();
  }

  showPortrait() {
    this.stopFrames();
    this.renderedTime = undefined;
    this.renderedAt = -Infinity;
    if (this.portrait) {
      this.draw(this.portrait, this.portrait.naturalWidth ?? this.portrait.width,
        this.portrait.naturalHeight ?? this.portrait.height);
    } else {
      this.hasFrame = false;
      this.updateVisibility();
    }
  }

  updateVisibility() {
    const showing = this.enabled && this.hasFrame;
    this.panel.hidden = !showing;
    if (this.button) {
      this.button.disabled = !this.hasFrame;
      this.button.setAttribute('aria-pressed', String(showing));
    }
  }

  stopFrames() {
    if (this.background) clearTimeout(this.frameRequest);
    else if (this.frameRequest && this.video.cancelVideoFrameCallback) {
      this.video.cancelVideoFrameCallback(this.frameRequest);
    } else if (this.frameRequest) cancelAnimationFrame(this.frameRequest);
    this.frameRequest = 0;
  }

  queueFrame() {
    if (!this.frameRequest && this.enabled && this.video.srcObject) {
      this.frameRequest = this.background
        ? setTimeout(() => this.renderVideo(performance.now()), 50)
        : this.video.requestVideoFrameCallback
          ? this.video.requestVideoFrameCallback(this.renderVideo)
          : requestAnimationFrame(this.renderVideo);
    }
  }

  renderVideo = (now) => {
    this.frameRequest = 0;
    const { currentTime, readyState, videoWidth, videoHeight } = this.video;
    if (!this.enabled || !this.video.srcObject) return;
    if (readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && currentTime !== this.renderedTime
        && videoWidth && videoHeight && (this.video.requestVideoFrameCallback || now - this.renderedAt >= 30)) {
      this.renderedTime = currentTime;
      this.renderedAt = now;
      this.draw(this.video, videoWidth, videoHeight);
    }
    this.queueFrame();
  };

  draw(source, width, height) {
    const scale = Math.min(1, maxFrameSide / Math.max(width, height));
    const w = Math.max(1, Math.round(width * scale));
    const h = Math.max(1, Math.round(height * scale));
    if (w !== this.canvas.width || h !== this.canvas.height) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    this.context.clearRect(0, 0, w, h);
    this.context.drawImage(source, 0, 0, w, h);
    // Read only the 24x24 probe on ordinary white/solid backgrounds.
    this.probe.drawImage(source, 0, 0, 24, 24);
    if (hasGreenBackdrop(this.probe.getImageData(0, 0, 24, 24))) {
      const frame = this.context.getImageData(0, 0, w, h);
      keyGreen(frame.data);
      this.context.putImageData(frame, 0, 0);
    }
    this.onFrame?.(this.canvas);
    if (!this.hasFrame) {
      this.hasFrame = true;
      this.updateVisibility();
    }
  }
}
