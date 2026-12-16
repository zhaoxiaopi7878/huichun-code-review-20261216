'use strict';

/* ============================================================
 * 后台：监听关键登录 Cookie 的变化，自动同步到本地服务
 * 服务地址 http://127.0.0.1:8765（cookie_sync_server.py）
 * ============================================================ */

const SYNC_BASE = 'http://127.0.0.1:8765';
const TARGET_DOMAINS = ['temu.com', 'kuajingmaihuo.com'];

/** 只有这些字段变化才值得同步，避免每个普通 cookie 变动都写盘 */
const KEY_NAME_RE = /mall_?id|token|session|passport|auth|uid|login|csrf|PASS_ID|seller/i;

const ckey = (c) =>
  `${c.partitionKey ? JSON.stringify(c.partitionKey) : ''}|${c.storeId || ''}|${c.domain}|${c.path}|${c.name}`;

const inTargetDomain = (domain) =>
  TARGET_DOMAINS.some((d) => domain === d || domain.endsWith('.' + d));

/** 稳定排序 + 同名按域名具体程度去重，保证同样的登录态生成同样的字符串 */
function stableCookieString(cookies) {
  const list = [...cookies].sort(
    (a, b) => (a.domain === b.domain ? a.name.localeCompare(b.name) : a.domain.localeCompare(b.domain))
  );
  const best = new Map();
  list.forEach((c, i) => {
    const score = (c.domain || '').length * 100 + (c.path || '').length;
    const cur = best.get(c.name);
    if (!cur || score > cur.score) best.set(c.name, { c, i, score });
  });
  return [...best.values()].sort((a, b) => a.i - b.i).map((x) => x.c);
}

async function collect() {
  const seen = new Set();
  const all = [];
  for (const domain of TARGET_DOMAINS) {
    let batch = [];
    try {
      batch = await chrome.cookies.getAll({ domain });
    } catch (e) {
      batch = [];
    }
    for (const c of batch) {
      const k = ckey(c);
      if (!seen.has(k)) {
        seen.add(k);
        all.push(c);
      }
    }
  }
  const list = stableCookieString(all);
  const mallidCookie = all.find((c) => /^mall_?id$/i.test(c.name) && /^\d{5,}$/.test(String(c.value).trim()));
  return {
    cookie: list.map((c) => `${c.name}=${c.value}`).join('; '),
    mallid: mallidCookie ? String(mallidCookie.value).trim() : '',
    count: list.length,
  };
}

async function saveState(patch) {
  const cur = await chrome.storage.local.get({ autoSync: false, lastSync: null, pendingSince: 0 });
  await chrome.storage.local.set({ ...cur, ...patch });
}

function flashBadge(text, color) {
  try {
    chrome.action.setBadgeBackgroundColor({ color: color || '#12805c' });
    chrome.action.setBadgeText({ text });
    setTimeout(() => chrome.action.setBadgeText({ text: '' }), 4000);
  } catch (e) {
    /* ignore */
  }
}

async function syncNow(trigger) {
  const st = await chrome.storage.local.get({ autoSync: false });
  if (trigger === 'auto' && !st.autoSync) return null;

  let collected;
  try {
    collected = await collect();
  } catch (e) {
    return null;
  }
  if (!collected.cookie || !collected.mallid) {
    await saveState({
      lastSync: { ok: false, at: Date.now(), trigger, error: '未读取到 mallid，可能未登录卖家后台' },
    });
    return null;
  }

  let data;
  try {
    const res = await fetch(SYNC_BASE + '/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        store_id: collected.mallid,
        cookie: collected.cookie,
        source: 'edge-extension',
        user_agent: navigator.userAgent,
        trigger,
      }),
    });
    data = await res.json();
  } catch (e) {
    data = { ok: false, error: '本地服务未启动（先运行 start_cookie_sync.bat）' };
  }

  await saveState({
    lastSync: {
      ...data,
      at: Date.now(),
      trigger,
      cookie_len: collected.cookie.length,
      cookie_count: collected.count,
    },
    pendingSince: 0,
  });
  flashBadge(data.ok ? '✓' : '!', data.ok ? '#12805c' : '#b45309');
  return data;
}

/* ---------- 变化监听（2 秒合并，避免登录过程多次写盘） ---------- */
let timer = null;
let pendingReason = '';

function schedule(reason) {
  pendingReason = reason;
  chrome.storage.local.set({ pendingSince: Date.now(), pendingReason: reason });
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => {
    timer = null;
    const why = pendingReason;
    pendingReason = '';
    syncNow('auto').catch(() => {});
  }, 2000);
}

chrome.cookies.onChanged.addListener((info) => {
  const c = info.cookie;
  if (!c || !c.domain || !inTargetDomain(c.domain.replace(/^\./, ''))) return;
  if (info.removed) return;
  if (!KEY_NAME_RE.test(c.name)) return;
  schedule('cookie:' + c.name);
});

/* ---------- 兜底：登录态可能在后台休眠期间变化过 ---------- */
try {
  chrome.alarms.create('cookie-sync-periodic', { periodInMinutes: 60 });
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === 'cookie-sync-periodic') syncNow('auto').catch(() => {});
  });
} catch (e) {
  /* 无 alarms 权限时忽略 */
}

/* ---------- 首次安装 ---------- */
chrome.runtime.onInstalled.addListener(async () => {
  const st = await chrome.storage.local.get(['autoSync']);
  // 默认关闭：先让用户手动同步一次、确认店铺对上了，再打开自动同步
  if (st.autoSync === undefined) await chrome.storage.local.set({ autoSync: false });
});

/* popup 也可直接调用（避免重复实现） */
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === 'sync-now') {
    syncNow(msg.trigger || 'manual').then((r) => sendResponse(r || { ok: false, error: '同步未执行' }));
    return true;
  }
  if (msg && msg.type === 'collect') {
    collect().then((r) => sendResponse(r)).catch(() => sendResponse(null));
    return true;
  }
  return false;
});
