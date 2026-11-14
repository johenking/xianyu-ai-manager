import {
  parsePairingBundle,
} from './lib.mjs';

const pairingInput = document.querySelector('#pairing');
const importButton = document.querySelector('#import');
const openButton = document.querySelector('#open-goofish');
const statusBox = document.querySelector('#status');

function setStatus(message, tone = '') {
  statusBox.textContent = message;
  statusBox.className = `status ${tone}`.trim();
}

async function activeTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  return tabs[0] || null;
}

async function extensionRequest(message) {
  const response = await chrome.runtime.sendMessage(message);
  if (!response?.ok) throw new Error(response?.error || '扩展后台处理失败');
  return response.data || {};
}

async function importCookies() {
  importButton.disabled = true;
  setStatus('正在读取当前浏览器里的闲鱼登录状态…');
  try {
    const pairing = parsePairingBundle(pairingInput.value);
    const tab = await activeTab();
    if (!tab?.id) throw new Error('未找到当前浏览器标签页');
    const result = await extensionRequest({
      type: 'XMC_MANUAL_IMPORT_START',
      pairing,
      tabId: tab.id,
    });
    pairingInput.value = '';
    if (result.state === 'success') {
      setStatus(result.message || '导入成功。', 'success');
    } else if (result.state === 'verification_required') {
      setStatus(result.message || '请在闲鱼官方消息页完成验证，扩展会自动继续。', 'warning');
    } else {
      setStatus(result.message || '平台连接暂时异常，扩展会自动重试。', 'warning');
    }
  } catch (error) {
    setStatus(error instanceof Error ? error.message : '导入失败，请重试', 'error');
  } finally {
    importButton.disabled = false;
  }
}

importButton.addEventListener('click', importCookies);
openButton.addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://www.goofish.com/im' });
});

extensionRequest({ type: 'XMC_MANUAL_IMPORT_STATUS' }).then((status) => {
  if (status.state === 'verification_required' || status.state === 'retryable_error') {
    setStatus(status.message || '扩展正在等待官方验证完成。', 'warning');
  } else if (status.state === 'expired') {
    setStatus(status.message || '配对已过期，请重新创建。', 'error');
  }
}).catch(() => undefined);
