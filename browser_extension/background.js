import {
    CONSOLE_ORIGIN,
    buildImportPayload,
    buildClientImportPayload,
  browserFamilyFromUserAgent,
  bytesToBase64Url,
  canonicalJson,
    collectAllowedCookies,
    formatConsoleError,
    cookieFingerprint,
    isHumanVerificationResponse,
    isAllowedHost,
    isConsolePageUrl,
    isRetryableConsoleResponse,
    selectCookieStore,
} from './lib.mjs';

const DB_NAME = 'xmc-client-device-v1';
const STORE_NAME = 'device';
const DEVICE_KEY = 'primary';
const LOGIN_URL = 'https://www.goofish.com/login';
const MESSAGE_URL = 'https://www.goofish.com/im';
const SESSION_KEY = 'clientLoginSessions';
const RENEWAL_KEY = 'clientRenewalSessions';
const MANUAL_IMPORT_KEY = 'manualImportSession';
const MANUAL_IMPORT_ALARM = 'manual-import-retry';
const BRIDGE_PROTOCOL_VERSION = 1;
const importDebounce = new Map();
let manualImportDebounce = null;
let manualImportFlight = null;

const decodeB64url = (value) => {
  const normalized = String(value || '').replace(/-/g, '+').replace(/_/g, '/');
  const binary = atob(normalized + '='.repeat((4 - normalized.length % 4) % 4));
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
};

const randomDeviceId = () => `device_${bytesToBase64Url(crypto.getRandomValues(new Uint8Array(24)))}`;

function openDatabase() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE_NAME);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function databaseValue(mode, value) {
  const database = await openDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = database.transaction(STORE_NAME, mode === 'read' ? 'readonly' : 'readwrite');
      const store = transaction.objectStore(STORE_NAME);
      const request = mode === 'read' ? store.get(DEVICE_KEY) : store.put(value, DEVICE_KEY);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  } finally {
    database.close();
  }
}

async function publicJwk(key) {
  const jwk = await crypto.subtle.exportKey('jwk', key);
  return { kty: 'EC', crv: 'P-256', x: jwk.x, y: jwk.y };
}

async function deviceIdentity() {
  let device = await databaseValue('read');
  if (!device) {
    const signing = await crypto.subtle.generateKey(
      { name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign', 'verify'],
    );
    const encryption = await crypto.subtle.generateKey(
      { name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveKey', 'deriveBits'],
    );
    device = {
      deviceId: randomDeviceId(),
      signingPrivateKey: signing.privateKey,
      signingPublicKey: signing.publicKey,
      encryptionPrivateKey: encryption.privateKey,
      encryptionPublicKey: encryption.publicKey,
    };
    await databaseValue('write', device);
  }
  const userAgent = navigator.userAgent;
  return {
    ...device,
    browserFamily: browserFamilyFromUserAgent(userAgent),
    signingPublicJwk: await publicJwk(device.signingPublicKey),
    encryptionPublicJwk: await publicJwk(device.encryptionPublicKey),
  };
}

async function sessionMap() {
  const stored = await chrome.storage.session.get(SESSION_KEY);
  return stored[SESSION_KEY] || {};
}

async function renewalMap() {
  const stored = await chrome.storage.session.get(RENEWAL_KEY);
  return stored[RENEWAL_KEY] || {};
}

async function saveRenewalMap(tasks) {
  await chrome.storage.session.set({ [RENEWAL_KEY]: tasks });
}

async function saveSessionMap(sessions) {
    await chrome.storage.session.set({ [SESSION_KEY]: sessions });
}

async function manualImportSession() {
  const stored = await chrome.storage.session.get(MANUAL_IMPORT_KEY);
  return stored[MANUAL_IMPORT_KEY] || null;
}

async function saveManualImportSession(session) {
  await chrome.storage.session.set({ [MANUAL_IMPORT_KEY]: session });
}

async function clearManualImportSession() {
  await chrome.storage.session.remove(MANUAL_IMPORT_KEY);
  await chrome.alarms.clear(MANUAL_IMPORT_ALARM);
}

function publicManualImportStatus(session) {
  if (!session) return { state: 'idle', message: '' };
  return {
    state: session.state || 'waiting',
    message: session.message || '',
    expiresAt: session.expiresAt,
  };
}

async function cookieStoreForTab(tabId) {
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const stores = await chrome.cookies.getAllCookieStores();
    const matched = (stores || []).find((store) => (store.tabIds || []).includes(tabId));
    if (matched) return matched.id;
    await new Promise((resolve) => setTimeout(resolve, 50 * (attempt + 1)));
  }
  const stores = await chrome.cookies.getAllCookieStores();
  const store = selectCookieStore(stores, tabId);
  if (!store) throw new Error('未找到当前登录标签页的 Cookie Store');
  return store.id;
}

async function cookiesFromStore(storeId) {
    return collectAllowedCookies(storeId, (details) => chrome.cookies.getAll(details));
}

function requireExtensionSender(sender) {
  const senderUrl = sender?.url || '';
  const ownOrigin = `chrome-extension://${chrome.runtime.id}/`;
  if (sender?.id !== chrome.runtime.id || !senderUrl.startsWith(ownOrigin)) {
    throw new Error('扩展内部命令来源无效');
  }
}

async function focusMessageVerificationPage(session) {
  const stores = await chrome.cookies.getAllCookieStores();
  const store = (stores || []).find((item) => item.id === session.storeId);
  const storeTabIds = new Set(store?.tabIds || []);
  const tabs = await chrome.tabs.query({
    url: ['https://www.goofish.com/im*', 'https://goofish.com/im*'],
  });
  let tab = tabs.find((item) => item.id && storeTabIds.has(item.id));
  if (tab?.id) {
    tab = await chrome.tabs.update(tab.id, { active: true });
    if (tab.windowId) await chrome.windows.update(tab.windowId, { focused: true });
  } else {
    tab = await chrome.tabs.create({ url: MESSAGE_URL, active: true });
  }
  const nextSession = { ...session, messageTabId: tab?.id || null };
  await saveManualImportSession(nextSession);
  return nextSession;
}

function manualImportError(result, status) {
  const error = new Error(formatConsoleError(result, status));
  error.code = result?.detail?.code || result?.error_code || '';
  error.status = status;
  return error;
}

async function postManualImport(session, payload) {
  const response = await fetch(session.importUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await response.json().catch(() => ({}));
  return { response, result };
}

async function runManualImport({ openVerificationPage = false } = {}) {
  if (manualImportFlight) return manualImportFlight;
  manualImportFlight = (async () => {
    let session = await manualImportSession();
    if (!session) return { state: 'idle', message: '' };
    if (Number(session.expiresAt || 0) <= Date.now() / 1000) {
      await clearManualImportSession();
      return { state: 'expired', message: '配对已过期，请在监控台重新创建。' };
    }

    const cookies = await cookiesFromStore(session.storeId);
    const payload = buildImportPayload({
      protocolVersion: session.protocolVersion,
      pairingId: session.pairingId,
      pairingToken: session.pairingToken,
      importUrl: session.importUrl,
      consoleOrigin: session.consoleOrigin,
      expiresAt: session.expiresAt,
    }, cookies, navigator.userAgent);
    const hasIdentity = payload.cookies.some((cookie) => cookie.name === 'unb' && cookie.value);
    const hasCore = payload.cookies.some((cookie) => (
      ['cookie2', '_m_h5_tk', 'sgcookie', 't'].includes(cookie.name) && cookie.value
    ));
    if (!hasIdentity || !hasCore) {
      await clearManualImportSession();
      throw new Error('未检测到完整闲鱼登录态。请先在当前浏览器登录闲鱼，再重新创建配对。');
    }

    let lastResult = {};
    let lastStatus = 0;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const { response, result } = await postManualImport(session, payload);
      lastResult = result;
      lastStatus = response.status;
      if (response.ok && result.success) {
        await clearManualImportSession();
        return {
          state: 'success',
          message: `导入成功，已验证 ${payload.cookies.length} 个 Cookie 字段。`,
          cookieCount: payload.cookies.length,
        };
      }
      if (isHumanVerificationResponse(result)) {
        session = {
          ...session,
          state: 'verification_required',
          message: '请在闲鱼官方消息页完成滑块验证，完成后扩展会自动继续导入。',
          lastAttemptAt: Date.now(),
        };
        await saveManualImportSession(session);
        chrome.alarms.create(MANUAL_IMPORT_ALARM, { periodInMinutes: 1 });
        if (openVerificationPage) session = await focusMessageVerificationPage(session);
        return publicManualImportStatus(session);
      }
      if (!isRetryableConsoleResponse(result, response.status)) {
        await clearManualImportSession();
        throw manualImportError(result, response.status);
      }
      await new Promise((resolve) => setTimeout(resolve, 800 * (attempt + 1)));
    }

    session = {
      ...session,
      state: 'retryable_error',
      message: formatConsoleError(lastResult, lastStatus),
      lastAttemptAt: Date.now(),
    };
    await saveManualImportSession(session);
    chrome.alarms.create(MANUAL_IMPORT_ALARM, { periodInMinutes: 1 });
    return publicManualImportStatus(session);
  })().finally(() => {
    manualImportFlight = null;
  });
  return manualImportFlight;
}

function scheduleManualImportRetry() {
  clearTimeout(manualImportDebounce);
  manualImportDebounce = setTimeout(() => {
    runManualImport().catch(() => undefined);
  }, 900);
}

async function startManualImport(message) {
  const pairing = message?.pairing || {};
  const storeId = await cookieStoreForTab(message?.tabId);
  const session = {
    protocolVersion: Number(pairing.protocolVersion),
    pairingId: String(pairing.pairingId || ''),
    pairingToken: String(pairing.pairingToken || ''),
    importUrl: String(pairing.importUrl || ''),
    consoleOrigin: String(pairing.consoleOrigin || ''),
    expiresAt: Number(pairing.expiresAt),
    storeId,
    state: 'validating',
    message: '正在验证闲鱼登录状态…',
    messageTabId: null,
    createdAt: Date.now(),
  };
  await saveManualImportSession(session);
  return runManualImport({ openVerificationPage: true });
}

async function signChallenge(identity, challenge, binding) {
  const proof = {
    version: 1,
    challenge_id: challenge.challenge_id,
    device_id: challenge.device_id,
    purpose: challenge.purpose,
    nonce: challenge.nonce,
    binding,
  };
  const signature = await crypto.subtle.sign(
    { name: 'ECDSA', hash: 'SHA-256' },
    identity.signingPrivateKey,
    new TextEncoder().encode(canonicalJson(proof)),
  );
  return bytesToBase64Url(signature);
}

async function decryptCredential(identity, task) {
  const encrypted = task.encrypted_payload;
  const ephemeralJwk = JSON.parse(encrypted.ephemeral_public_key);
  const ephemeralKey = await crypto.subtle.importKey(
    'jwk', ephemeralJwk, { name: 'ECDH', namedCurve: 'P-256' }, false, [],
  );
  const sharedBits = await crypto.subtle.deriveBits(
    { name: 'ECDH', public: ephemeralKey }, identity.encryptionPrivateKey, 256,
  );
  const aad = decodeB64url(encrypted.aad);
  const infoPrefix = new TextEncoder().encode('xmc-client-renewal-v1\0');
  const aadHash = new Uint8Array(await crypto.subtle.digest('SHA-256', aad));
  const info = new Uint8Array(infoPrefix.length + aadHash.length);
  info.set(infoPrefix);
  info.set(aadHash, infoPrefix.length);
  const hkdfBase = await crypto.subtle.importKey('raw', sharedBits, 'HKDF', false, ['deriveKey']);
  const key = await crypto.subtle.deriveKey({
    name: 'HKDF', hash: 'SHA-256', salt: decodeB64url(encrypted.salt), info,
  }, hkdfBase, { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
  const plaintext = await crypto.subtle.decrypt({
    name: 'AES-GCM', iv: decodeB64url(encrypted.nonce), additionalData: aad,
  }, key, decodeB64url(encrypted.ciphertext));
  return JSON.parse(new TextDecoder().decode(plaintext));
}

async function jsonRequest(path, body) {
  const response = await fetch(`${CONSOLE_ORIGIN}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.success) {
    const detail = result.detail;
    throw new Error((detail && typeof detail === 'object' ? detail.message : detail)
      || result.message || `监控台返回 ${response.status}`);
  }
  return result.data;
}

async function renewalProof(identity, purpose, binding) {
  const challenge = await jsonRequest('/api/client-browser/renewal/challenge', {
    device_id: identity.deviceId,
    purpose,
  });
  return {
    device_id: identity.deviceId,
    challenge_id: challenge.challenge_id,
    signature: await signChallenge(identity, challenge, binding),
  };
}

async function fillOfficialLogin(tabId, credential) {
  const injection = await chrome.scripting.executeScript({
    target: { tabId },
    world: 'ISOLATED',
    func: (username, password) => {
      const visible = (element) => Boolean(element && element.getClientRects().length);
      const passwordInput = [...document.querySelectorAll('input[type="password"]')].find(visible);
      const accountInput = [...document.querySelectorAll('input')].find((element) => (
        visible(element)
        && element !== passwordInput
        && ['text', 'tel', 'email'].includes(element.type || 'text')
      ));
      if (!passwordInput || !accountInput) return { state: 'login_form_missing' };
      const setValue = (element, value) => {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
        setter?.call(element, value);
        element.dispatchEvent(new Event('input', { bubbles: true }));
        element.dispatchEvent(new Event('change', { bubbles: true }));
      };
      setValue(accountInput, username);
      setValue(passwordInput, password);
      const agreement = [...document.querySelectorAll('input[type="checkbox"]')]
        .find((element) => visible(element) && !element.checked);
      agreement?.click();
      const button = [...document.querySelectorAll('button,input[type="submit"]')]
        .find((element) => visible(element) && !element.disabled);
      if (!button) return { state: 'login_submit_missing' };
      button.click();
      return { state: 'submitted' };
    },
    args: [credential.username, credential.password],
  });
  return injection[0]?.result || { state: 'login_form_missing' };
}

async function reportRenewalResult(taskId, outcome, errorCode, cookies, userAgent = navigator.userAgent) {
  const identity = await deviceIdentity();
  const tasks = await renewalMap();
  const task = tasks[taskId];
  if (!task) return;
  const purpose = outcome === 'action_required' ? 'renewal_action_required' : 'renewal_complete';
  const binding = {
    device_id: identity.deviceId,
    task_id: taskId,
    account_id: task.accountId,
    outcome,
  };
  const proof = await renewalProof(identity, purpose, binding);
  await jsonRequest('/api/client-browser/renewal/' + encodeURIComponent(taskId) + '/result', {
    ...proof,
    outcome,
    error_code: errorCode || '',
    cookies,
    user_agent: userAgent,
  });
}

async function startLogin(command, sender) {
  const identity = await deviceIdentity();
  if (command.deviceId !== identity.deviceId) throw new Error('当前页面绑定的不是此浏览器设备');
  const sessions = await sessionMap();
  const existing = sessions[command.sessionId];
  if (existing && existing.expiresAt > Date.now() / 1000 && !existing.imported) {
    const existingTab = await chrome.tabs.get(existing.officialTabId).catch(() => null);
    if (existingTab?.id) {
      await chrome.tabs.update(existingTab.id, { active: true }).catch(() => undefined);
      if (existingTab.windowId) {
        await chrome.windows.update(existingTab.windowId, { focused: true }).catch(() => undefined);
      }
      return { started: true, reused: true, sessionId: command.sessionId };
    }
    delete sessions[command.sessionId];
  }
  const consoleTabId = sender.tab?.id || null;
  for (const [sessionId, session] of Object.entries(sessions)) {
    if (sessionId === command.sessionId || session.consoleTabId !== consoleTabId || session.imported) continue;
    await chrome.tabs.remove(session.officialTabId).catch(() => undefined);
    delete sessions[sessionId];
  }
  const tab = await chrome.tabs.create({ url: LOGIN_URL, active: true });
  if (!tab.id) throw new Error('当前浏览器未能打开登录页');
  const storeId = await cookieStoreForTab(tab.id);
  sessions[command.sessionId] = {
    sessionId: command.sessionId,
    mode: command.mode,
    officialTabId: tab.id,
    consoleTabId,
    storeId,
    expiresAt: command.expiresAt,
    imported: false,
    startedAt: Date.now() / 1000,
  };
  await saveSessionMap(sessions);
  return { started: true, sessionId: command.sessionId };
}

function requireConsoleSender(sender) {
  const senderUrl = sender?.url || sender?.tab?.url || '';
  if (!isConsolePageUrl(senderUrl)) throw new Error('当前设备浏览器命令来源无效');
}

async function checkRenewalTask(taskId) {
  const tasks = await renewalMap();
  const task = tasks[taskId];
  if (!task || !['claimed', 'action_required'].includes(task.state)) return;
  const tab = await chrome.tabs.get(task.tabId).catch(() => null);
  if (!tab?.url) return;
  const cookies = await cookiesFromStore(task.storeId);
  const hasIdentity = cookies.some((cookie) => cookie.name === 'unb' && cookie.value);
  const hasCore = cookies.some((cookie) => ['cookie2', '_m_h5_tk', 'sgcookie', 't'].includes(cookie.name) && cookie.value);
  const fingerprintChanged = cookieFingerprint(cookies) !== task.baselineFingerprint;
  if (hasIdentity && hasCore && fingerprintChanged) {
    try {
      await reportRenewalResult(taskId, 'completed', '', cookies);
      await chrome.tabs.remove(task.tabId).catch(() => undefined);
      delete tasks[taskId];
      await saveRenewalMap(tasks);
      return;
    } catch (_) {
      // The official platform probe has not accepted this state yet.
    }
  }
  const pageState = (String(tab.title || '') + ' ' + String(tab.url || '')).toLowerCase();
  if (task.state === 'action_required') {
    if (Date.now() / 1000 < task.expiresAt + 14 * 60) {
      setTimeout(() => checkRenewalTask(taskId), 2000);
    }
    return;
  }
  if (/verify|captcha|punish|sec|滑块|验证|人脸|短信/.test(pageState)) {
    await reportRenewalResult(taskId, 'action_required', 'human_verification_required', []);
    task.state = 'action_required';
    tasks[taskId] = task;
    await saveRenewalMap(tasks);
    await chrome.tabs.update(task.tabId, { active: true }).catch(() => undefined);
    return;
  }
  if (Date.now() / 1000 < task.expiresAt) setTimeout(() => checkRenewalTask(taskId), 1500);
}

async function claimRenewalTask() {
  const identity = await deviceIdentity();
  const binding = { device_id: identity.deviceId, operation: 'claim_next' };
  const proof = await renewalProof(identity, 'renewal_claim', binding);
  const task = await jsonRequest('/api/client-browser/renewal/claim', proof);
  if (!task) return;
  const credential = await decryptCredential(identity, task);
  try {
    const tab = await chrome.tabs.create({ url: LOGIN_URL, active: false });
    if (!tab.id) throw new Error('未能打开当前设备续期标签页');
    const storeId = await cookieStoreForTab(tab.id);
    const baselineCookies = await cookiesFromStore(storeId);
    const tasks = await renewalMap();
    tasks[task.task_id] = {
      taskId: task.task_id,
      accountId: task.account_id,
      tabId: tab.id,
      storeId,
      expiresAt: task.expires_at,
      state: 'claimed',
      baselineFingerprint: cookieFingerprint(baselineCookies),
    };
    await saveRenewalMap(tasks);
    await new Promise((resolve) => {
      const listener = (tabId, info) => {
        if (tabId === tab.id && info.status === 'complete') {
          chrome.tabs.onUpdated.removeListener(listener);
          resolve();
        }
      };
      chrome.tabs.onUpdated.addListener(listener);
      setTimeout(() => {
        chrome.tabs.onUpdated.removeListener(listener);
        resolve();
      }, 15000);
    });
    const result = await fillOfficialLogin(tab.id, credential);
    if (result.state !== 'submitted') {
      await reportRenewalResult(task.task_id, 'action_required', result.state, []);
      tasks[task.task_id].state = 'action_required';
      await saveRenewalMap(tasks);
      await chrome.tabs.update(tab.id, { active: true }).catch(() => undefined);
    } else {
      setTimeout(() => checkRenewalTask(task.task_id), 2500);
    }
  } finally {
    credential.username = '';
    credential.password = '';
  }
}

async function notifyConsole(session, message) {
  if (!session.consoleTabId) return;
  await chrome.tabs.sendMessage(session.consoleTabId, message).catch(() => undefined);
}

async function tryImport(sessionId) {
  const sessions = await sessionMap();
  const session = sessions[sessionId];
  if (!session || session.imported || session.expiresAt <= Date.now() / 1000) return;
  const tab = await chrome.tabs.get(session.officialTabId).catch(() => null);
  if (!tab?.url) return;
  const host = new URL(tab.url).hostname;
  if (!isAllowedHost(host)) return;
  const cookies = await cookiesFromStore(session.storeId);
  const hasIdentity = cookies.some((cookie) => cookie.name === 'unb' && cookie.value);
  const hasCore = cookies.some((cookie) => ['cookie2', '_m_h5_tk', 'sgcookie', 't'].includes(cookie.name) && cookie.value);
  if (!hasIdentity || !hasCore) return;

  const identity = await deviceIdentity();
  const challenge = await jsonRequest(
    `/api/client-browser/sessions/${encodeURIComponent(sessionId)}/challenge`,
    { device_id: identity.deviceId, mode: session.mode },
  );
  const binding = { session_id: sessionId, mode: session.mode, device_id: identity.deviceId };
  const signature = await signChallenge(identity, challenge, binding);
  const payload = buildClientImportPayload({
    sessionId,
    deviceId: identity.deviceId,
    mode: session.mode,
    challengeId: challenge.challenge_id,
    signature,
  }, cookies, navigator.userAgent);
  const imported = await jsonRequest('/api/client-browser/import', payload);
  session.imported = true;
  session.accountId = imported.account_id;
  sessions[sessionId] = session;
  await saveSessionMap(sessions);
  await notifyConsole(session, {
    type: 'XMC_CLIENT_BROWSER_IMPORTED',
    sessionId,
    accountId: imported.account_id,
    state: imported.state,
  });
}

function scheduleImport(sessionId) {
  clearTimeout(importDebounce.get(sessionId));
  importDebounce.set(sessionId, setTimeout(() => {
    tryImport(sessionId).catch(async (error) => {
      const sessions = await sessionMap();
      const session = sessions[sessionId];
      if (session) await notifyConsole(session, {
        type: 'XMC_CLIENT_BROWSER_PROGRESS',
        sessionId,
        message: error instanceof Error ? error.message : '正在等待登录完成',
      });
    });
  }, 700));
}

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== 'complete') return;
  const sessions = await sessionMap();
  Object.values(sessions).forEach((session) => {
    if (session.officialTabId === tabId) scheduleImport(session.sessionId);
  });
  const renewals = await renewalMap();
  Object.values(renewals).forEach((task) => {
    if (task.tabId === tabId) setTimeout(() => checkRenewalTask(task.taskId), 500);
  });
  const manualSession = await manualImportSession();
  if (manualSession && (!manualSession.messageTabId || manualSession.messageTabId === tabId)) {
    scheduleManualImportRetry();
  }
});

chrome.cookies.onChanged.addListener(async (changeInfo) => {
  if (!isAllowedHost(changeInfo.cookie.domain)) return;
  const sessions = await sessionMap();
  Object.values(sessions).forEach((session) => scheduleImport(session.sessionId));
  const renewals = await renewalMap();
  Object.values(renewals).forEach((task) => setTimeout(() => checkRenewalTask(task.taskId), 500));
  scheduleManualImportRetry();
});

async function injectConsoleBridgeIntoOpenTabs() {
  const tabs = await chrome.tabs.query({ url: `${CONSOLE_ORIGIN}/*` });
  await Promise.all(tabs.map(async (tab) => {
    if (!tab.id) return;
    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ['content.js'],
    }).catch(() => undefined);
  }));
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create('client-renewal-poll', { periodInMinutes: 1 });
  injectConsoleBridgeIntoOpenTabs().catch(() => undefined);
});

chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create('client-renewal-poll', { periodInMinutes: 1 });
  injectConsoleBridgeIntoOpenTabs().catch(() => undefined);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === 'client-renewal-poll') {
    claimRenewalTask().catch(() => undefined);
  } else if (alarm.name === MANUAL_IMPORT_ALARM) {
    runManualImport().catch(() => undefined);
  }
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  (async () => {
    if (message?.type === 'XMC_MANUAL_IMPORT_START') {
      requireExtensionSender(sender);
      return startManualImport(message);
    }
    if (message?.type === 'XMC_MANUAL_IMPORT_STATUS') {
      requireExtensionSender(sender);
      return publicManualImportStatus(await manualImportSession());
    }
    if (message?.type === 'XMC_MANUAL_IMPORT_CANCEL') {
      requireExtensionSender(sender);
      await clearManualImportSession();
      return { state: 'cancelled', message: '已取消本次导入。' };
    }
    requireConsoleSender(sender);
    if (message?.type === 'XMC_GET_DEVICE') {
      const identity = await deviceIdentity();
      return {
        deviceId: identity.deviceId,
        browserFamily: identity.browserFamily,
        extensionVersion: chrome.runtime.getManifest().version,
        protocolVersion: BRIDGE_PROTOCOL_VERSION,
        signingPublicJwk: identity.signingPublicJwk,
        encryptionPublicJwk: identity.encryptionPublicJwk,
      };
    }
    if (message?.type === 'XMC_START_LOGIN') return startLogin(message, sender);
    if (message?.type === 'XMC_CONFIRM_LOGIN') {
      const sessions = await sessionMap();
      const session = sessions[message.sessionId];
      if (!session || session.accountId !== message.accountId) throw new Error('登录确认不匹配');
      await chrome.tabs.remove(session.officialTabId).catch(() => undefined);
      delete sessions[message.sessionId];
      await saveSessionMap(sessions);
      return { confirmed: true };
    }
    if (message?.type === 'XMC_CANCEL_LOGIN') {
      const sessions = await sessionMap();
      const session = sessions[message.sessionId];
      if (session) await chrome.tabs.remove(session.officialTabId).catch(() => undefined);
      delete sessions[message.sessionId];
      await saveSessionMap(sessions);
      return { cancelled: true };
    }
    throw new Error('未知当前设备浏览器命令');
  })().then(
    (data) => sendResponse({ ok: true, data }),
    (error) => sendResponse({
      ok: false,
      code: message?.type === 'XMC_GET_DEVICE'
        ? 'device_initialization_failed'
        : 'browser_command_failed',
      error: error instanceof Error ? error.message : '命令失败',
    }),
  );
  return true;
});
