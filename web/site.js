import { configureStudio, showStudioError } from './studio.js';

Promise.all([fetch('/api/config'), fetch('/api/characters')]).then((responses) => {
  if (responses.some((response) => !response.ok)) throw new Error('配置加载失败');
  return Promise.all(responses.map((response) => response.json()));
}).then(([config, payload]) => {
  configureStudio(config, payload.characters || []);
}).catch(() => {
  showStudioError('口播服务配置获取失败，请刷新页面重试。');
});
