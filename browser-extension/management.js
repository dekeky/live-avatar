import { DEFAULT_VOICE, VOICES } from './voices.js';

const $ = (id) => document.getElementById(id);
const automaticOrigins = new Set(['https://finclaw.chat', 'https://chatgpt.com', 'https://chat.deepseek.com']);
let sites = [];
let activeTab;
let activeUrl;
let widget;
let editorFor;
let characters;
let selectedCharacter;

function httpsURL(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.username && !url.password) return url;
  } catch {
    return undefined;
  }
}

async function request(data) {
  const result = await chrome.runtime.sendMessage(data);
  if (!result?.ok) throw new Error(result?.message || '扩展暂不可用。');
  return result.value;
}

async function run(action) {
  $('notice').hidden = true;
  try {
    await action();
  } catch (error) {
    $('notice').textContent = error.message || '操作未完成。';
    $('notice').hidden = false;
  }
}

function currentSite() {
  return sites.find((site) => site.origin === activeUrl?.origin);
}

function renderCurrent() {
  const saved = currentSite();
  $('probe').hidden = !activeUrl || Boolean(widget?.found);
  $('join').hidden = !widget?.found || Boolean(saved);
  $('join-detail').hidden = $('join').hidden;
  $('pause').hidden = !saved;
  $('visibility').hidden = !saved;
  $('pause').textContent = saved?.paused ? '继续播报' : '暂停';
  $('visibility').textContent = saved?.hidden ? '显示数字人' : '隐藏数字人';
  $('current-status').textContent = !activeUrl ? '在问答网页打开扩展即可管理本站。'
    : widget?.status || (saved ? '等待网页检测' : '打开对话后检测当前网页。');
}

async function readCurrent() {
  if (activeTab?.id) {
    widget = await chrome.tabs.sendMessage(activeTab.id, { type: 'read-widget-state' }).catch(() => undefined);
    activeUrl ||= httpsURL(widget?.site?.url);
  }
  renderCurrent();
}

function showEditor(site) {
  editorFor = site?.origin;
  $('editor-title').textContent = editorFor ? '编辑网址' : '添加网址';
  $('site-label').value = site?.label || '';
  $('site-url').value = site?.url || '';
  $('editor').hidden = false;
  $('site-label').focus();
}

function action(text, handler) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = text;
  button.addEventListener('click', handler);
  return button;
}

function renderSites() {
  const filter = $('filter').value.trim().toLowerCase();
  const matches = sites.filter((site) => (site.label + ' ' + site.url).toLowerCase().includes(filter));
  $('sites').replaceChildren(...matches.map((site) => {
    const row = document.createElement('div');
    row.className = 'site';
    const title = document.createElement('strong');
    title.textContent = site.label;
    const url = document.createElement('small');
    url.textContent = site.url;
    const actions = document.createElement('div');
    actions.className = 'actions';
    actions.append(action('编辑', () => showEditor(site)), action('移除', () => run(async () => {
      await request({ type: 'remove-site', origin: site.origin });
    })));
    row.append(title, url, actions);
    return row;
  }));
  $('empty').textContent = filter ? '暂无匹配网址。' : '暂无已加入的网址。';
  $('empty').hidden = Boolean(matches.length);
}

const character = $('character');
const characterStatus = $('character-status');

function renderCharacters() {
  if (!characters) return;
  const unavailable = selectedCharacter && !characters.some((item) => item.id === selectedCharacter);
  character.replaceChildren(new Option('自动选择', ''), ...characters.map(({ name, id }) => new Option(name, id)));
  if (unavailable) {
    const option = new Option('已选形象不可用', selectedCharacter);
    option.disabled = true;
    character.add(option);
  }
  character.value = selectedCharacter ?? '';
  characterStatus.textContent = unavailable ? '请选择另一个形象，或恢复自动选择。'
    : characters.length ? '' : '请在形象管理中添加形象并完成头部裁剪。';
  characterStatus.hidden = !characterStatus.textContent;
}

async function loadCharacters() {
  try {
    characters = await request({ type: 'characters' });
    renderCharacters();
    character.disabled = false;
  } catch {
    character.replaceChildren(new Option('暂时无法加载形象'));
    characterStatus.textContent = '请重新打开扩展，刷新形象列表。';
    characterStatus.hidden = false;
  }
}

async function refresh() {
  const preferences = await request({ type: 'settings' });
  sites = preferences.sites;
  selectedCharacter = preferences.characterId;
  $('voice').value = preferences.voice;
  renderCharacters();
  renderCurrent();
  renderSites();
}

async function authorize(url) {
  if (!automaticOrigins.has(url.origin) && !url.port) {
    const allowed = await chrome.permissions.request({ origins: [url.origin + '/*'] });
    if (!allowed) throw new Error('已取消网站授权。');
  }
}

$('probe').addEventListener('click', () => run(async () => {
  await authorize(activeUrl);
  await request({ type: 'probe-page', tabId: activeTab.id, url: activeUrl.href });
  await readCurrent();
}));

$('join').addEventListener('click', () => run(async () => {
  const site = widget?.site;
  if (!site) return;
  await authorize(new URL(site.url));
  await request({ type: 'save-site', site });
  await refresh();
}));

for (const [id, field] of [['pause', 'paused'], ['visibility', 'hidden']]) {
  $(id).addEventListener('click', () => run(async () => {
    const site = currentSite();
    if (site) await request({ type: 'site-state', origin: site.origin, field, value: !site[field] });
  }));
}

$('add').addEventListener('click', () => showEditor(widget?.site));
$('filter').addEventListener('input', renderSites);
$('cancel-edit').addEventListener('click', () => { $('editor').hidden = true; });
$('editor').addEventListener('submit', (event) => {
  event.preventDefault();
  run(async () => {
    const url = httpsURL($('site-url').value.trim());
    if (!url) throw new Error('请输入 HTTPS 网页地址。');
    await authorize(url);
    await request({
      type: 'save-site',
      previous: editorFor,
      site: { url: url.href, label: $('site-label').value },
    });
    $('editor').hidden = true;
  });
});

character.addEventListener('change', () => run(async () => {
  const id = character.value || null;
  character.disabled = true;
  try {
    await request({ type: 'character', id });
    selectedCharacter = id;
  } finally {
    renderCharacters();
    character.disabled = false;
  }
}));

const sample = $('sample');
for (const voice of VOICES) $('voice').add(new Option(voice.label, voice.id));
$('voice').value = DEFAULT_VOICE;
$('voice').addEventListener('change', () => run(async () => {
  sample.pause();
  await request({ type: 'voice', id: $('voice').value });
}));
$('preview').addEventListener('click', () => run(async () => {
  if (!sample.paused) {
    sample.pause();
    return;
  }
  sample.src = VOICES.find((voice) => voice.id === $('voice').value).sample;
  await sample.play();
}));
sample.addEventListener('play', () => { $('preview').textContent = '停止试听'; });
sample.addEventListener('pause', () => { $('preview').textContent = '试听'; });
sample.addEventListener('ended', () => { $('preview').textContent = '试听'; });

chrome.runtime.onMessage.addListener((data, sender) => {
  if (sender.id === chrome.runtime.id && sender.tab?.id === activeTab?.id && data?.type === 'widget-state') {
    widget = data.state;
    renderCurrent();
  }
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && (changes.agentSites || changes.agentVoice || changes.agentCharacterId)) run(refresh);
});

run(async () => {
  [activeTab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  activeUrl = httpsURL(activeTab?.url);
  await Promise.all([refresh().then(loadCharacters), readCurrent()]);
});
