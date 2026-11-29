'use strict';

const installer = document.getElementById('installer');
const button = document.getElementById('store-install');
const help = document.getElementById('install-help');
const beta = document.getElementById('beta-install');

function verifiedListing(value, origin, pathPrefix) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.origin === origin && !url.username && !url.password
        && url.pathname.startsWith(pathPrefix) && /\/[a-p]{32}\/?$/.test(url.pathname)) {
      return url.href;
    }
  } catch {
    return null;
  }
  return null;
}

function showStore(url, label) {
  button.href = url;
  button.textContent = label;
  help.textContent = '在浏览器商店确认添加后，使用引导会自动打开。';
  button.hidden = false;
  help.hidden = false;
  beta.open = false;
}

function edgeVersionAtLeast(version, minimumVersion) {
  const versionFormat = /^\d{1,5}(?:\.\d{1,5}){0,3}$/;
  if (!versionFormat.test(version) || !versionFormat.test(minimumVersion)) return false;
  const published = version.split('.').map(Number);
  const minimum = minimumVersion.split('.').map(Number);
  for (let index = 0; index < 4; index++) {
    const difference = (published[index] ?? 0) - (minimum[index] ?? 0);
    if (difference) return difference > 0;
  }
  return true;
}

async function edgePackageAvailable(listing, minimumVersion) {
  const id = new URL(listing).pathname.match(/\/([a-p]{32})\/?$/)[1];
  const namespace = 'http://www.google.com/update2/response';
  try {
    const response = await fetch('./edge-store-update.xml', {
      cache: 'no-store',
      signal: AbortSignal.timeout(5500),
    });
    if (!response.ok) return false;
    const xml = new DOMParser().parseFromString(await response.text(), 'application/xml');
    return [...xml.getElementsByTagNameNS(namespace, 'app')].some((app) => {
      const update = app.getElementsByTagNameNS(namespace, 'updatecheck')[0];
      return app.getAttribute('appid') === id && app.getAttribute('status') === 'ok'
        && update?.getAttribute('status') === 'ok'
        && (!minimumVersion || edgeVersionAtLeast(update.getAttribute('version'), minimumVersion));
    });
  } catch {
    return false;
  }
}

const edge = verifiedListing(installer.dataset.edgeListing, 'https://microsoftedge.microsoft.com', '/addons/detail/');
const chromeStore = verifiedListing(installer.dataset.chromeListing, 'https://chromewebstore.google.com', '/detail/');
const agent = navigator.userAgent;
const mobile = navigator.userAgentData?.mobile || /Android|iPhone|iPad|iPod/.test(agent);
const isEdge = /Edg\//.test(agent);
const isChrome = /Chrom(e|ium)\//.test(agent);

if (mobile || (!isEdge && !isChrome)) {
  help.textContent = '请在电脑的 Chrome 或 Edge 打开此页。';
  help.hidden = false;
  beta.open = false;
} else {
  if (chromeStore) showStore(chromeStore, isEdge ? '从 Chrome 商店添加' : '添加到 Chrome');
  if (isEdge && edge) {
    if (installer.hasAttribute('data-edge-check')) {
      const minimumVersion = installer.dataset.edgeMinimumVersion;
      if (!chromeStore) {
        help.textContent = minimumVersion
          ? 'Edge 商店提供 ' + minimumVersion + ' 后，这里会自动显示安装按钮。'
          : 'Edge 商店上架后，这里会显示安装按钮。';
        help.hidden = false;
      }
      edgePackageAvailable(edge, minimumVersion).then((available) => {
        if (available) showStore(edge, '添加到 Microsoft Edge');
      });
    } else {
      showStore(edge, '添加到 Microsoft Edge');
    }
  }
}
