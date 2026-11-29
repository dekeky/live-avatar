const installers = {
  macos: {
    label: 'macOS 14 及以上',
    filename: 'LiveAvatarDesktop-macOS.dmg',
    instructions: '打开下载的磁盘映像，将桌面组件拖到「应用程序」并打开一次。',
  },
  windows: {
    label: 'Windows 10 / 11',
    filename: 'LiveAvatarDesktop-Windows.exe',
    instructions: '打开下载的安装程序并确认。安装程序会自动匹配处理器。',
  },
};

export function desktopPlatform(browser = navigator) {
  const platform = browser.userAgentData?.platform || browser.platform || '';
  const userAgent = browser.userAgent || '';
  if (browser.userAgentData?.mobile || /Android|iPhone|iPad|iPod|Mobile/.test(userAgent)) return '';
  if (/Mac/i.test(platform) && browser.maxTouchPoints > 1) return '';
  if (/Win/i.test(platform) || /Windows NT/.test(userAgent)) return 'windows';
  if (/Mac/i.test(platform) || /Macintosh/.test(userAgent)) return 'macos';
  return '';
}

function readRelease() {
  return fetch('/static/desktop-installers/release.json', { cache: 'no-store', signal: AbortSignal.timeout(3000) })
    .then((response) => response.ok ? response.json() : {})
    .catch(() => ({}));
}

function downloadAddress(installer, release) {
  const origin = new URL(release?.downloadOrigin || location.origin, location.origin);
  const secureOrigin = origin.protocol === 'https:' && origin.hostname === location.hostname
    && !origin.username && !origin.password;
  return new URL('/static/desktop-installers/' + installer.filename, secureOrigin ? origin.origin : location.origin);
}

export class NativeDesktop {
  constructor({ token, connectPreview, hasCharacter }) {
    this.button = document.getElementById('desktop-toggle');
    this.message = document.getElementById('desktop-message');
    this.dialog = document.getElementById('desktop-setup');
    this.platformSelect = document.getElementById('desktop-platform');
    this.download = document.getElementById('desktop-download');
    this.instructions = document.getElementById('desktop-instructions');
    this.launch = document.getElementById('desktop-launch');
    this.detected = desktopPlatform();
    this.release = readRelease();
    this.token = token;
    this.connectPreview = connectPreview;
    this.hasCharacter = hasCharacter;
    this.phase = 'closed';
    this.version = 0;
    this.enabled = false;
    this.platformSelect.value = this.detected || 'macos';

    this.button.addEventListener('click', () => {
      if (this.phase === 'open') this.close();
      else if (this.detected && this.wasConnected()) this.open();
      else this.showSetup();
    });
    this.launch.addEventListener('click', () => this.open());
    this.platformSelect.addEventListener('change', () => this.updateInstaller());
  }

  get active() {
    return this.phase === 'opening' || this.phase === 'open';
  }

  wasConnected() {
    try {
      return localStorage.getItem('avatar.nativeDesktop') === this.detected;
    } catch {
      return false;
    }
  }

  rememberConnection(connected) {
    try {
      if (connected) localStorage.setItem('avatar.nativeDesktop', this.detected);
      else localStorage.removeItem('avatar.nativeDesktop');
    } catch {
      // An explicit open button still works if storage access is blocked.
    }
  }

  setEnabled(enabled) {
    this.enabled = enabled;
    this.updateButton();
  }

  setMessage(text = '') {
    this.message.textContent = text;
    this.message.hidden = !text;
  }

  updateButton() {
    this.button.disabled = !this.enabled || this.phase === 'opening' || this.phase === 'closing';
    this.button.setAttribute('aria-pressed', String(this.phase === 'open'));
    this.button.textContent = this.phase === 'open' ? '关闭桌面形象' : '桌面形象';
    this.launch.disabled = !this.enabled || !this.detected || !this.token || this.phase !== 'closed';
  }

  showSetup() {
    if (!this.dialog.open) this.dialog.showModal();
    this.updateInstaller();
  }

  async updateInstaller() {
    const platform = this.platformSelect.value;
    const chosen = installers[platform];
    const request = this.installerRequest = (this.installerRequest || 0) + 1;
    this.download.hidden = true;
    this.instructions.textContent = '正在检查安装包…';
    try {
      const release = await this.release;
      if (request !== this.installerRequest) return;
      const address = downloadAddress(chosen, release);
      const response = await fetch(address, { method: 'HEAD', cache: 'no-store', signal: AbortSignal.timeout(3000) });
      if (request !== this.installerRequest) return;
      if (response.ok) {
        this.download.href = address;
        this.download.download = chosen.filename;
        this.download.textContent = '下载 ' + chosen.label + ' 版';
        this.download.hidden = false;
        this.instructions.textContent = chosen.instructions
          + (release?.preview ? ' 这是未公开签名的测试包，系统可能要求确认。' : '');
        return;
      }
    } catch {
      if (request !== this.installerRequest) return;
    }
    this.instructions.textContent = chosen.label + ' 的安装包目前不可下载。已安装的用户可以直接打开桌面形象。';
  }

  async control(action) {
    const response = await fetch('/api/desktop', {
      method: 'POST', cache: 'no-store', signal: AbortSignal.timeout(3000),
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: this.token, action }),
    });
    if (!response.ok) throw new Error('桌面连接请求失败');
    return (await response.json()).connected;
  }

  open() {
    if (!this.enabled || !this.detected || !this.token || this.phase !== 'closed') return;
    if (!this.hasCharacter()) {
      this.dialog.close();
      this.setMessage('请先选择绿幕形象。');
      document.getElementById('character').focus();
      return;
    }
    if (!this.connectPreview()) {
      this.dialog.close();
      this.setMessage('实时预览未连接，请重试。');
      return;
    }
    this.dialog.close();
    this.phase = 'opening';
    this.deadline = performance.now() + 23_000;
    this.updateButton();
    this.setMessage('正在打开透明桌面形象… 如有提示，请选择「打开」。');
    this.poll(++this.version);
    window.location.assign('live-avatar-desktop://show?ticket=' + this.token);
  }

  async poll(version) {
    const connected = await this.control('status').catch(() => null);
    if (version !== this.version || !this.active) return;
    if (connected) {
      if (this.phase === 'opening') this.rememberConnection(true);
      this.phase = 'open';
      this.setMessage();
    } else if (this.phase === 'open' && connected === false) {
      this.phase = 'closed';
    } else if (this.phase === 'opening' && performance.now() >= this.deadline) {
      this.phase = 'closed';
      this.rememberConnection(false);
      this.setMessage('桌面组件未连接。请安装或重新打开。');
      this.showSetup();
    }
    this.updateButton();
    if (this.active) this.timer = setTimeout(() => this.poll(version), 850);
  }

  async close() {
    clearTimeout(this.timer);
    const version = ++this.version;
    this.phase = 'closing';
    this.updateButton();
    try {
      await this.control('close');
      this.phase = 'closed';
      this.setMessage();
    } catch {
      this.phase = 'open';
      this.setMessage('未能收起桌面形象，请重试。');
      this.timer = setTimeout(() => this.poll(version), 850);
    }
    this.updateButton();
  }
}
