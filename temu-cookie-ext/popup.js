'use strict';

/* ============================================================
 * Temu Cookie 提取器
 * 读取浏览器中已登录 Temu / 商家后台的 Cookie，支持多种导出格式。
 * ============================================================ */

const TARGET_DOMAINS = ['temu.com', 'kuajingmaihuo.com'];

/** 出现这些字段基本可以确认处于登录态 */
const LOGIN_HINTS = [
  'mallid', 'access_token', 'token', 'session', 'sessionid', 'login',
  'uid', 'userid', 'user_id', 'auth', 'passport', 'csrf', 'seller', 'mmsc',
];

/** 扩展环境判断：直接双击 popup.html 预览时会走演示数据 */
const IS_EXT = typeof chrome !== 'undefined' && !!chrome.cookies && !!(chrome.runtime && chrome.runtime.id);

const el = (id) => document.getElementById(id);

/** 登录必需的字段：服务端会用 cookie_pool.py 的实际模板覆盖这份默认值 */
const DEFAULT_LOGIN_FIELDS = [
  'api_uid', '_nano_fp', '_bee', 'njrpl', 'dilx', 'hfsc', 'sessionType', 'seller_temp', 'mallid',
];

const state = {
  cookies: [],
  picked: new Set(),
  revealed: new Set(),
  keyword: '',
  domainView: '__all__',
  tabUrl: '',
  tabId: null,
  storage: null,
  lastFmt: '',
  slim: true,
  loginFields: DEFAULT_LOGIN_FIELDS.slice(),
};

/* ---------------- 工具 ---------------- */

const ckey = (c) =>
  `${c.partitionKey ? JSON.stringify(c.partitionKey) : ''}|${c.storeId || ''}|${c.domain}|${c.path}|${c.name}`;

function slimCookies() {
  const names = new Set(state.loginFields.map((n) => String(n).toLowerCase()));
  return state.cookies.filter((c) => names.has(String(c.name).toLowerCase()));
}

function applySelection() {
  const src = state.slim ? slimCookies() : state.cookies;
  state.picked = new Set(src.map(ckey));
}

function updateSlimBtn() {
  const btn = el('btnSlim');
  if (!btn) return;
  btn.textContent = state.slim ? `精简 ${state.loginFields.length}` : '全部字段';
  btn.classList.toggle('on', state.slim);
  btn.title = state.slim
    ? `只勾选 ${state.loginFields.length} 个登录必需字段（${state.loginFields.join(', ')}）`
    : '当前勾选全部字段，点击切回精简';
}

function toast(msg) {
  const t = el('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => t.classList.remove('show'), 1800);
}

async function copyText(text, label) {
  if (!text) {
    toast('没有可复制的内容');
    return false;
  }
  let ok = false;
  try {
    await navigator.clipboard.writeText(text);
    ok = true;
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.top = '-1000px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      ok = document.execCommand('copy');
    } catch (_) {
      ok = false;
    }
    ta.remove();
  }
  toast(ok ? `已复制${label ? '「' + label + '」' : ''} · ${text.length} 字符` : '复制失败，请手动选择文本复制');
  return ok;
}

function expiryText(c) {
  if (c.session || !c.expirationDate) return '会话级';
  const ms = c.expirationDate * 1000;
  const days = Math.ceil((ms - Date.now()) / 86400000);
  const d = new Date(ms).toISOString().slice(0, 10);
  if (days <= 0) return `${d}（已过期）`;
  return `${d}（${days} 天）`;
}

function isLoginCookie(c) {
  const name = String(c.name || '').toLowerCase();
  const val = String(c.value || '');
  if (val.length < 6) return false;
  return LOGIN_HINTS.some((h) => name.includes(h));
}

/** 店铺 ID：优先 mallid cookie，其次从其它 cookie 值里找 mallid=数字 */
function detectMallid(list) {
  const direct = list.find((c) => /^mall_?id$/i.test(c.name) && /^\d{5,}$/.test(String(c.value).trim()));
  if (direct) return String(direct.value).trim();
  for (const c of list) {
    const m = /(?:^|[;\s])mall_?id=(\d{5,})/i.exec(String(c.value || ''));
    if (m) return m[1];
  }
  return '';
}

/** 浏览器发送 Cookie 时同名会按 domain/path 具体程度取舍，这里模拟同样的优先级 */
function dedupeByName(list) {
  const best = new Map();
  list.forEach((c, i) => {
    const score = (c.domain || '').length * 100 + (c.path || '').length;
    const cur = best.get(c.name);
    if (!cur || score > cur.score) best.set(c.name, { c, i, score });
  });
  return [...best.values()].sort((a, b) => a.i - b.i).map((x) => x.c);
}

/* ---------------- 读取 Cookie ---------------- */

async function loadCookies(preserveSelection) {
  const prev = new Set(state.picked);
  let items = [];

  if (IS_EXT) {
    const seen = new Set();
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
          items.push(c);
        }
      }
    }
  } else {
    items = MOCK_COOKIES.slice();
  }

  items.sort((a, b) => (a.domain === b.domain ? a.name.localeCompare(b.name) : a.domain.localeCompare(b.domain)));
  state.cookies = items;

  if (preserveSelection) {
    state.picked = new Set(items.map(ckey).filter((k) => prev.has(k)));
  } else {
    applySelection();
  }

  renderDomainFilter();
  renderList();
  renderStats();
}

/* ---------------- 渲染 ---------------- */

function renderDomainFilter() {
  const sel = el('domainFilter');
  const keep = sel.value || '__all__';
  const counts = new Map();
  for (const c of state.cookies) counts.set(c.domain, (counts.get(c.domain) || 0) + 1);

  sel.innerHTML = '';
  const all = document.createElement('option');
  all.value = '__all__';
  all.textContent = `全部域名 (${state.cookies.length})`;
  sel.appendChild(all);

  [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .forEach(([d, n]) => {
      const o = document.createElement('option');
      o.value = d;
      o.textContent = `${d} (${n})`;
      sel.appendChild(o);
    });

  sel.value = [...sel.options].some((o) => o.value === keep) ? keep : '__all__';
  state.domainView = sel.value;
}

function visibleCookies() {
  const kw = state.keyword.trim().toLowerCase();
  return state.cookies.filter((c) => {
    if (state.domainView !== '__all__' && c.domain !== state.domainView) return false;
    if (!kw) return true;
    return (
      String(c.name).toLowerCase().includes(kw) ||
      String(c.value).toLowerCase().includes(kw) ||
      String(c.domain).toLowerCase().includes(kw)
    );
  });
}

function renderList() {
  const box = el('cookieList');
  const items = visibleCookies();
  box.innerHTML = '';

  if (!items.length) {
    const p = document.createElement('p');
    p.className = 'empty';
    p.textContent = state.cookies.length
      ? '没有匹配的 Cookie，换个关键词试试。'
      : '未读取到 Cookie。请先在浏览器中登录 Temu 卖家后台，再点击右上角 ⟳ 刷新。';
    box.appendChild(p);
    return;
  }

  const nameCount = new Map();
  state.cookies.forEach((c) => nameCount.set(c.name, (nameCount.get(c.name) || 0) + 1));

  const frag = document.createDocumentFragment();
  for (const c of items) {
    const k = ckey(c);
    const on = state.picked.has(k);

    const row = document.createElement('div');
    row.className = 'row' + (on ? '' : ' is-off');

    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = on;
    cb.addEventListener('change', () => {
      if (cb.checked) state.picked.add(k);
      else state.picked.delete(k);
      row.classList.toggle('is-off', !cb.checked);
      renderStats();
    });

    const main = document.createElement('div');
    main.className = 'main';

    const line1 = document.createElement('div');
    line1.className = 'line1';
    const nm = document.createElement('div');
    nm.className = 'nm';
    nm.textContent = c.name;
    nm.title = c.name;
    line1.appendChild(nm);

    if ((nameCount.get(c.name) || 0) > 1) {
      const t = document.createElement('span');
      t.className = 'tag warn';
      t.textContent = '重名';
      t.title = '同名 Cookie 存在于多个域名，复制时会按域名具体程度去重';
      line1.appendChild(t);
    }
    if (c.httpOnly) {
      const t = document.createElement('span');
      t.className = 'tag';
      t.textContent = 'HttpOnly';
      line1.appendChild(t);
    }
    if (c.partitionKey) {
      const t = document.createElement('span');
      t.className = 'tag';
      t.textContent = '分区';
      line1.appendChild(t);
    }

    const val = document.createElement('div');
    val.className = 'val';
    const open = state.revealed.has(k);
    val.classList.toggle('open', open);
    val.textContent = open ? String(c.value) : '•••••••••••••';

    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `${c.domain} · ${c.path || '/'} · ${expiryText(c)}${c.secure ? ' · Secure' : ''}${
      open ? ` · ${String(c.value).length} 字符` : ''
    }`;

    main.appendChild(line1);
    main.appendChild(val);
    main.appendChild(meta);

    const eye = document.createElement('button');
    eye.className = 'eye';
    eye.type = 'button';
    eye.textContent = open ? '隐藏' : '显示';
    eye.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (state.revealed.has(k)) state.revealed.delete(k);
      else state.revealed.add(k);
      renderList();
    });

    row.appendChild(cb);
    row.appendChild(main);
    row.appendChild(eye);

    row.addEventListener('click', (ev) => {
      if (ev.target === cb || ev.target === eye) return;
      cb.checked = !cb.checked;
      cb.dispatchEvent(new Event('change'));
    });

    frag.appendChild(row);
  }
  box.appendChild(frag);
}

function renderStats() {
  el('statTotal').textContent = state.cookies.length;

  const picked = state.cookies.filter((c) => state.picked.has(ckey(c)));
  el('statPicked').textContent = `${picked.length} / ${state.cookies.length}`;
  el('statPicked').title = state.slim
    ? `精简模式：只勾选 ${state.loginFields.length} 个登录字段（共 ${state.cookies.length} 个 Cookie）`
    : `全部字段模式：已勾选 ${picked.length} 个`;

  const loginHits = state.cookies.filter(isLoginCookie);
  const loginEl = el('statLogin');
  loginEl.textContent = loginHits.length ? '疑似已登录' : '未检测到';
  loginEl.className = loginHits.length ? 'ok' : 'warn';
  loginEl.title = loginHits.length
    ? '识别到会话类字段：' + loginHits.map((c) => c.name).slice(0, 12).join(', ')
    : '未识别到会话类字段，请确认已登录卖家后台';

  const mallid = detectMallid(picked.length ? picked : state.cookies);
  const mallEl = el('statMallid');
  mallEl.textContent = mallid || '未找到';
  mallEl.className = 'mono ' + (mallid ? '' : 'dim');
  mallEl.title = mallid ? `店铺 ID ${mallid}，点击复制` : '未在 Cookie 中找到 mallid';

  const visible = visibleCookies();
  el('btnToggleAll').textContent =
    visible.length && visible.every((c) => state.picked.has(ckey(c))) ? '全不选' : '全选';
}

/* ---------------- 导出 ---------------- */

function chosen() {
  return state.cookies.filter((c) => state.picked.has(ckey(c)));
}

const cookieString = (list) => list.map((c) => `${c.name}=${c.value}`).join('; ');

function buildFormat(fmt) {
  const all = chosen();
  if (!all.length) return '';

  switch (fmt) {
    case 'cookie':
      return cookieString(dedupeByName(all));

    case 'header':
      return `Cookie: ${cookieString(dedupeByName(all))}`;

    case 'pool': {
      const mallid = detectMallid(all) || detectMallid(state.cookies) || '<填店铺ID>';
      const pair = JSON.stringify(cookieString(dedupeByName(all)));
      return `{"shop_id": ${JSON.stringify(mallid)}, "cookie": ${pair}},`;
    }

    case 'json':
      return JSON.stringify(
        all.map((c) => ({
          name: c.name,
          value: c.value,
          domain: c.domain,
          path: c.path || '/',
          secure: !!c.secure,
          httpOnly: !!c.httpOnly,
          hostOnly: !!c.hostOnly,
          session: !c.expirationDate,
          expirationDate: c.expirationDate ?? null,
          sameSite: c.sameSite || 'unspecified',
          ...(c.partitionKey ? { partitionKey: c.partitionKey } : {}),
        })),
        null,
        2
      );

    case 'netscape': {
      const lines = ['# Netscape HTTP Cookie File', '# Generated by Temu Cookie Extractor', ''];
      for (const c of all) {
        lines.push(
          [
            c.domain,
            c.hostOnly ? 'FALSE' : 'TRUE',
            c.path || '/',
            c.secure ? 'TRUE' : 'FALSE',
            c.expirationDate ? Math.floor(c.expirationDate) : 0,
            c.name,
            c.value,
          ].join('\t')
        );
      }
      return lines.join('\n') + '\n';
    }

    case 'playwright': {
      const ss = { no_restriction: 'None', lax: 'Lax', strict: 'Strict' };
      const body = all
        .map((c) => {
          const parts = [
            `name: ${JSON.stringify(String(c.name))}`,
            `value: ${JSON.stringify(String(c.value))}`,
            `domain: ${JSON.stringify(c.domain)}`,
            `path: ${JSON.stringify(c.path || '/')}`,
          ];
          if (c.expirationDate) parts.push(`expires: ${Math.floor(c.expirationDate)}`);
          parts.push(`httpOnly: ${!!c.httpOnly}`, `secure: ${!!c.secure}`);
          const s = ss[c.sameSite];
          if (s) parts.push(`sameSite: '${s}'`);
          return `  { ${parts.join(', ')} },`;
        })
        .join('\n');
      return `await context.addCookies([\n${body}\n]);`;
    }

    default:
      return '';
  }
}

async function useFormat(fmt, label) {
  const text = buildFormat(fmt);
  state.lastFmt = fmt;
  el('preview').value = text;
  el('exportHint').textContent = text
    ? `${fmt === 'json' ? 'JSON' : fmt === 'netscape' ? 'cookies.txt' : '文本'} · ${text.length} 字符`
    : '没有勾选任何 Cookie';
  if (!text) {
    toast('没有勾选任何 Cookie');
    return;
  }
  await copyText(text, label);
}

/* ---------------- 本地存储 ---------------- */

function readStorageInPage() {
  const dump = (s) => {
    const out = {};
    for (let i = 0; i < s.length; i++) {
      const k = s.key(i);
      out[k] = s.getItem(k);
    }
    return out;
  };
  const safe = (fn, fallback) => {
    try {
      return fn();
    } catch (e) {
      return fallback;
    }
  };
  return {
    href: location.href,
    origin: location.origin,
    local: safe(() => dump(window.localStorage), {}),
    session: safe(() => dump(window.sessionStorage), {}),
  };
}

function storageRow(kind, key, value) {
  const row = document.createElement('div');
  row.className = 'row';

  const main = document.createElement('div');
  main.className = 'main';

  const line1 = document.createElement('div');
  line1.className = 'line1';
  const nm = document.createElement('div');
  nm.className = 'nm';
  nm.textContent = key;
  const tag = document.createElement('span');
  tag.className = 'tag';
  tag.textContent = kind;
  line1.appendChild(nm);
  line1.appendChild(tag);

  const val = document.createElement('div');
  val.className = 'val';
  const s = String(value);
  val.textContent = s.length > 160 ? s.slice(0, 160) + ' …' : s;

  main.appendChild(line1);
  main.appendChild(val);

  const btn = document.createElement('button');
  btn.className = 'eye';
  btn.type = 'button';
  btn.textContent = '复制';
  btn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    copyText(s, key);
  });

  row.appendChild(main);
  row.appendChild(btn);
  row.addEventListener('click', () => {
    if (s.length > 160) copyText(s, key);
  });
  return row;
}

function renderStorage() {
  const box = el('storageList');
  box.innerHTML = '';
  if (!state.storage) return;

  const { local = {}, session = {} } = state.storage;
  const keys = Object.keys(local);
  const sKeys = Object.keys(session);

  if (!keys.length && !sKeys.length) {
    const p = document.createElement('p');
    p.className = 'empty';
    p.textContent = '当前页面的 localStorage / sessionStorage 为空。';
    box.appendChild(p);
    return;
  }

  keys.forEach((k) => box.appendChild(storageRow('local', k, local[k])));
  sKeys.forEach((k) => box.appendChild(storageRow('session', k, session[k])));
}

async function grabStorage() {
  if (!IS_EXT) {
    state.storage = {
      origin: 'https://agentseller.temu.com',
      local: MOCK_STORAGE.local,
      session: MOCK_STORAGE.session,
    };
    renderStorage();
    toast('演示模式：已载入示例 localStorage');
    return;
  }

  box_placeholder: {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    const tab = tabs && tabs[0];
    if (!tab || tab.id == null) {
      toast('未找到当前标签页');
      break box_placeholder;
    }
    try {
      const [res] = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: readStorageInPage,
      });
      if (!res || !res.result) {
        toast('读取失败，请在 Temu 页面重试');
        break box_placeholder;
      }
      state.storage = res.result;
      renderStorage();
      toast('已读取 localStorage');
    } catch (e) {
      toast('无法访问该页面，请在 temu.com 域下使用');
    }
  }
}

/* ---------------- 同步到 cookie_pool.py / MySQL ---------------- */

const SYNC_BASE = 'http://127.0.0.1:8765';

const SyncStore = {
  async get(defaults) {
    if (IS_EXT && chrome.storage) return chrome.storage.local.get(defaults);
    return { autoSync: false, lastSync: null, ...defaults };
  },
  async set(obj) {
    if (IS_EXT && chrome.storage) return chrome.storage.local.set(obj);
  },
};

async function fetchStatus() {
  try {
    const res = await fetch(SYNC_BASE + '/status', { cache: 'no-store' });
    if (!res.ok) throw new Error('status ' + res.status);
    return await res.json();
  } catch (e) {
    if (!IS_EXT) return MOCK_STATUS; // 独立预览时用示例数据，真实环境返回 null
    return null;
  }
}

function syncTag(s) {
  const t = document.createElement('span');
  t.className = 'tag';
  if (s.in_session) {
    t.textContent = s.consistent ? '已同步' : '待同步';
    if (!s.consistent) t.classList.add('warn');
  } else if (s.in_file) {
    t.textContent = '未入加密库';
    t.classList.add('warn');
  } else {
    t.textContent = '仅留痕';
    t.classList.add('warn');
  }
  return t;
}

function renderSyncShops(box, shops) {
  box.innerHTML = '';
  if (!shops || !shops.length) {
    const p = document.createElement('p');
    p.className = 'empty';
    p.textContent = 'cookie_pool.py 里没有店铺条目。';
    box.appendChild(p);
    return;
  }
  for (const s of shops) {
    const row = document.createElement('div');
    row.className = 'row';
    const main = document.createElement('div');
    main.className = 'main';
    const line1 = document.createElement('div');
    line1.className = 'line1';
    const nm = document.createElement('div');
    nm.className = 'nm';
    nm.textContent = s.shop_name || '未命名店铺';
    line1.appendChild(nm);
    line1.appendChild(syncTag(s));
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `${s.store_id} · ${s.session_alias || '—'} · ${s.synced_at || '未同步过'}`;
    main.appendChild(line1);
    main.appendChild(meta);
    row.appendChild(main);
    box.appendChild(row);
  }
}

async function renderSyncPane() {
  const st = await SyncStore.get({ autoSync: false, lastSync: null });
  el('autoSync').checked = !!st.autoSync;

  const info = await fetchStatus();
  const dot = el('syncDot');
  const shopsBox = el('syncShops');

  if (!info) {
    dot.className = 'dot off';
    el('syncService').textContent = '本地服务未启动 · 先运行 start_cookie_sync.bat';
    el('syncTarget').textContent = '离线';
    el('syncTarget').classList.add('dim');
    shopsBox.innerHTML = '';
    const p = document.createElement('p');
    p.className = 'empty';
    p.textContent = '服务离线，读不到店铺状态。运行 server\\start_cookie_sync.bat 后点右上「刷新」。';
    shopsBox.appendChild(p);
  } else {
    dot.className = 'dot on';
    const sd = info.session_db || {};
    const db = info.mysql || {};
    if (sd.enabled !== false && sd.ok) {
      const aliases = (sd.aliases || []).join(', ');
      el('syncService').textContent =
        `加密库 ${aliases || ''} · ${sd.stores || 0} 家` + (info.__demo ? '（演示数据）' : '');
      el('syncService').title = sd.path || '';
    } else if (sd.enabled === false) {
      el('syncService').textContent = '服务在线 · 加密库未启用';
      el('syncService').title = '';
    } else {
      el('syncService').textContent = '服务在线 · 加密库读取失败';
      el('syncService').title = sd.error || '';
    }
    el('syncTarget').textContent =
      'DPAPI 加密库' + (info.write_file ? ' + cookie_pool.py' : '');
    el('syncTarget').title = db.ok
      ? `留痕表 ${db.database}.${db.table}（不含 Cookie 原文）`
      : 'MySQL 留痕不可用';
    el('syncTarget').classList.toggle('dim', !db.ok);
    renderSyncShops(shopsBox, info.shops);
  }

  const mallid = detectMallid(chosen()) || detectMallid(state.cookies);
  el('syncStore').textContent = mallid || '未找到 mallid';
  el('syncStore').title = mallid || '';

  const last = st.lastSync;
  if (last && last.at) {
    const t = new Date(last.at).toLocaleTimeString('zh-CN', { hour12: false });
    const map = { updated: '已更新', appended: '已新增', skipped: '无变化跳过', created: '已创建', scanned: '全店扫描' };
    if (!last.ok) {
      el('syncLast').textContent = `最近同步 ${t} · 失败：${last.error || '未知错误'}`;
    } else if (last.action === 'scanned') {
      el('syncLast').textContent =
        `最近同步 ${t} · 全部店铺：更新 ${last.updated || 0} 家、跳过 ${last.skipped || 0} 家`;
    } else {
      el('syncLast').textContent =
        `最近同步 ${t} · ${map[last.action] || last.action || ''} · ${last.shop_name || last.store_id || ''}`;
    }
  } else {
    el('syncLast').textContent = '最近一次同步：—';
  }
}

async function doSyncNow() {
  if (state.slim) {
    const missing = missingLoginFields();
    if (missing.length) {
      toast(`缺少登录字段：${missing.join(', ')}，请重新登录后台后再同步`);
      return;
    }
  }
  const picked = chosen();
  const cookie = cookieString(dedupeByName(picked));
  const mallid = detectMallid(picked) || detectMallid(state.cookies);

  if (!cookie) {
    toast('没有勾选任何 Cookie');
    return;
  }
  if (!mallid) {
    toast('未找到 mallid，无法定位店铺');
    return;
  }

  const btn = el('btnSyncNow');
  btn.disabled = true;
  btn.textContent = '同步中…';
  try {
    const res = await fetch(SYNC_BASE + '/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        store_id: mallid,
        cookie,
        source: 'edge-extension',
        user_agent: navigator.userAgent,
        trigger: 'manual',
      }),
    });
    const data = await res.json().catch(() => ({ ok: false, error: '响应解析失败' }));
    if (data.ok) {
      const map = { updated: '已更新', appended: '已新增', skipped: '内容未变化，已跳过' };
      toast(`${map[data.action] || '已同步'} · ${data.shop_name || mallid}`);
      if (data.warning) toast('注意：' + data.warning);
    } else {
      toast('同步失败：' + (data.error || '未知错误'));
    }
    await SyncStore.set({ lastSync: { ...data, at: Date.now(), trigger: 'manual' } });
    await renderSyncPane();
  } catch (e) {
    toast('连不上本地服务，请先运行 start_cookie_sync.bat');
    await SyncStore.set({ lastSync: { ok: false, at: Date.now(), error: '本地服务未启动' } });
    await renderSyncPane();
  } finally {
    btn.disabled = false;
    btn.textContent = '立即同步';
  }
}

function missingLoginFields() {
  const have = new Set(chosen().map((c) => String(c.name).toLowerCase()));
  return state.loginFields.filter((n) => !have.has(String(n).toLowerCase()));
}

async function doSyncAll() {
  if (state.slim) {
    const missing = missingLoginFields();
    if (missing.length) {
      toast(`缺少登录字段：${missing.join(', ')}，请重新登录后台或点「精简」重置勾选`);
      return;
    }
  }
  const cookie = cookieString(dedupeByName(chosen()));
  if (!cookie) {
    toast('没有可用的登录 Cookie，请切到精简模式');
    return;
  }

  const btn = el('btnSyncAll');
  btn.disabled = true;
  btn.textContent = '扫描中…';
  try {
    const res = await fetch(SYNC_BASE + '/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        cookie,
        source: 'edge-extension',
        user_agent: navigator.userAgent,
        trigger: 'scan',
      }),
    });
    const data = await res.json().catch(() => ({ ok: false, error: '响应解析失败' }));
    if (data.ok) {
      if (data.action === 'skipped' || !data.updated) {
        toast(`全部 ${data.skipped || 0} 家店铺已是最新，无需写入`);
      } else {
        toast(
          `已写入加密库${data.alias ? '（' + data.alias + '）' : ''}：${data.updated} 家` +
          (data.skipped ? `，${data.skipped} 家无变化` : '')
        );
      }
      if (data.warning) toast('注意：' + data.warning);
    } else {
      toast('扫描失败：' + (data.error || '未知错误'));
    }
    await SyncStore.set({ lastSync: { ...data, at: Date.now(), trigger: 'scan' } });
    await renderSyncPane();
  } catch (e) {
    toast('连不上本地服务，请先运行 start_cookie_sync.bat');
  } finally {
    btn.disabled = false;
    btn.textContent = '同步全部店铺';
  }
}

/* ---------------- 初始化 ---------------- */

function switchTab(name) {
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('is-active', t.dataset.pane === name));
  document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('is-active', p.dataset.pane === name));
  if (name === 'sync') renderSyncPane().catch(() => {});
}

async function initSiteLine() {
  let url = '';
  if (IS_EXT) {
    try {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      url = (tab && tab.url) || '';
      state.tabId = tab && tab.id;
    } catch (e) {
      url = '';
    }
  } else {
    url = 'https://agentseller.temu.com/goods/list';
  }
  state.tabUrl = url;

  const line = el('siteLine');
  if (!url) {
    line.textContent = '目标域：temu.com / *.temu.com';
    return;
  }
  try {
    const u = new URL(url);
    const host = u.hostname;
    const matched = TARGET_DOMAINS.some((d) => host === d || host.endsWith('.' + d));
    line.textContent = matched ? `当前页面：${host} ✓` : `当前页面：${host}（非 Temu 域，仅 Cookie 可用）`;
    line.classList.toggle('warn', !matched);
  } catch (e) {
    line.textContent = '目标域：temu.com / *.temu.com';
  }
}

function bind() {
  el('btnRefresh').addEventListener('click', async () => {
    await initSiteLine();
    await loadCookies(true);
    toast('已刷新');
  });

  el('search').addEventListener('input', (e) => {
    state.keyword = e.target.value;
    renderList();
  });

  el('domainFilter').addEventListener('change', (e) => {
    state.domainView = e.target.value;
    renderList();
  });

  el('btnSlim').addEventListener('click', () => {
    state.slim = !state.slim;
    applySelection();
    updateSlimBtn();
    renderList();
    renderStats();
    toast(
      state.slim
        ? `精简模式：只勾选 ${state.loginFields.length} 个登录字段`
        : `全部字段模式：已勾选 ${state.cookies.length} 个`
    );
  });

  el('btnToggleAll').addEventListener('click', () => {
    const visible = visibleCookies();
    const allPicked = visible.every((c) => state.picked.has(ckey(c)));
    visible.forEach((c) => (allPicked ? state.picked.delete(ckey(c)) : state.picked.add(ckey(c))));
    renderList();
    renderStats();
  });

  el('btnCopyHeader').addEventListener('click', () => useFormat('cookie', 'Cookie 串'));
  el('btnCopyPool').addEventListener('click', () => useFormat('pool', 'cookie_pool 条目'));

  el('mallidBox').addEventListener('click', () => {
    const mallid = el('statMallid').textContent;
    if (mallid && mallid !== '—' && mallid !== '未找到') copyText(mallid, 'mallid');
    else toast('未找到 mallid 字段');
  });

  document.querySelectorAll('.tab').forEach((t) => {
    t.addEventListener('click', () => switchTab(t.dataset.pane));
  });

  document.querySelectorAll('.fmt').forEach((b) => {
    b.addEventListener('click', () => useFormat(b.dataset.fmt, b.textContent.trim()));
  });

  el('btnDownload').addEventListener('click', async () => {
    const text = el('preview').value || buildFormat(state.lastFmt || 'cookie');
    if (!text) {
      toast('没有可下载的内容');
      return;
    }
    const isJson = state.lastFmt === 'json';
    const filename = `temu-cookies-${new Date().toISOString().slice(0, 10)}.${isJson ? 'json' : 'txt'}`;

    if (IS_EXT && chrome.downloads) {
      try {
        await chrome.downloads.download({
          url: 'data:application/octet-stream;charset=utf-8,' + encodeURIComponent(text),
          filename,
          saveAs: true,
        });
        return;
      } catch (e) {
        /* 回退到 a 标签 */
      }
    }
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  });

  el('btnGrabStorage').addEventListener('click', grabStorage);

  el('btnSyncAll').addEventListener('click', doSyncAll);

  el('btnSyncNow').addEventListener('click', doSyncNow);

  el('btnSyncRefresh').addEventListener('click', () => {
    renderSyncPane().catch(() => {});
    toast('已刷新同步状态');
  });

  el('autoSync').addEventListener('change', async (e) => {
    await SyncStore.set({ autoSync: e.target.checked });
    toast(e.target.checked ? '自动同步已开启：Cookie 变化后约 2 秒写入' : '自动同步已关闭');
  });

  el('btnCopyStorage').addEventListener('click', () => {
    if (!state.storage) {
      toast('请先读取 localStorage');
      return;
    }
    copyText(JSON.stringify(state.storage, null, 2), 'localStorage JSON');
  });
}

/* ---------------- 演示数据（非扩展环境预览用） ---------------- */

const _mockExp = (days) => Math.floor(Date.now() / 1000) + 86400 * days;
const MOCK_COOKIES = [
  { name: 'api_uid', value: 'CqF8k2v1XmZ9pQ4rT7yU', domain: '.temu.com', path: '/', secure: false, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(120), sameSite: 'lax' },
  { name: '_nano_fp', value: 'XmQ8pQ4rX0Yb~Wq2oJ9kA1cD3eF5gH', domain: '.temu.com', path: '/', secure: true, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(90), sameSite: 'no_restriction' },
  { name: '_bee', value: 'XmQ8pQ4rX0YbWq2oJ9kA1cD3eF5gH7iJ', domain: '.temu.com', path: '/', secure: true, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(60), sameSite: 'lax' },
  { name: 'njrpl', value: 'XmQ8pQ4rX0YbWq2oJ9kA1cD3eF5gH7iJ', domain: '.temu.com', path: '/', secure: true, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(60), sameSite: 'lax' },
  { name: 'dilx', value: 'TESTONLY_placeholder', domain: '.temu.com', path: '/', secure: true, httpOnly: false, hostOnly: false, session: false, expirationDate: _mockExp(60), sameSite: 'lax' },
  { name: 'hfsc', value: 'TESTONLY_placeholder', domain: '.temu.com', path: '/', secure: true, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(60), sameSite: 'lax' },
  { name: 'sessionType', value: '0', domain: 'agentseller.temu.com', path: '/', secure: true, httpOnly: false, hostOnly: true, session: true, sameSite: 'lax' },
  { name: 'seller_temp', value: 'TESTONLY_placeholder', domain: '.temu.com', path: '/', secure: true, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(30), sameSite: 'lax' },
  { name: 'mallid', value: '98660000000000001', domain: '.temu.com', path: '/', secure: true, httpOnly: true, hostOnly: false, session: false, expirationDate: _mockExp(30), sameSite: 'no_restriction' },
  { name: 'PASS_ID', value: 'TESTONLY_placeholder', domain: '.temu.com', path: '/', secure: true, httpOnly: false, hostOnly: false, session: false, expirationDate: _mockExp(180), sameSite: 'no_restriction' },
  { name: 'csrf_token', value: 'TESTONLY_placeholder', domain: 'agentseller.temu.com', path: '/', secure: true, httpOnly: false, hostOnly: true, session: true, sameSite: 'strict' },
  { name: 'region', value: '0', domain: '.temu.com', path: '/', secure: false, httpOnly: false, hostOnly: false, session: false, expirationDate: _mockExp(365), sameSite: 'lax' },
  { name: 'language', value: 'zh-CN', domain: 'agentseller.temu.com', path: '/', secure: false, httpOnly: false, hostOnly: true, session: false, expirationDate: _mockExp(365), sameSite: 'lax' },
];

const MOCK_STORAGE = {
  local: {
    'seller_shop_info': '{"mallId":"98660000000000001","shopName":"Demo Store"}',
    'last_category_id': '12897',
    'keepalive_at': '1765699200000',
  },
  session: { 'tab_id': 'draft-01' },
};

/** 独立预览时的同步面板示例数据，真实环境不会被使用 */
const MOCK_STATUS = {
  ok: true,
  __demo: true,
  login_fields: ['api_uid', '_nano_fp', '_bee', 'njrpl', 'dilx', 'hfsc', 'sessionType', 'seller_temp', 'mallid'],
  cookie_pool_path: 'E:/ai工作区/temu-upload/商品上架草稿箱代码/cookie_pool.py',
  write_file: false,
  session_db: {
    enabled: true, ok: true, aliases: ['temu01'], stores: 3, accounts: 1,
    path: 'C:/Users/.../AppData/Local/temu-upload/seller-stores.sqlite3',
  },
  mysql: { ok: true, database: 'product_center', table: 'shop_session_sync' },
  shops: [
    { store_id: '98660000000000001', shop_name: '示例店铺 A', in_session: true, session_alias: 'temu01', in_file: true, in_db: true, consistent: true, synced_at: '2026-12-14 15:46:23' },
    { store_id: '98660000000000002', shop_name: '示例店铺 B', in_session: true, session_alias: 'temu01', in_file: true, in_db: true, consistent: false, synced_at: '2026-12-14 14:02:11' },
    { store_id: '98660000000000003', shop_name: '示例店铺 C', in_session: false, session_alias: '', in_file: true, in_db: false, consistent: false, synced_at: '' },
  ],
};

/* ---------------- 启动 ---------------- */

(async function main() {
  bind();
  if (!IS_EXT) {
    const tip = document.createElement('div');
    tip.className = 'empty';
    tip.style.padding = '0 12px 6px';
    tip.style.margin = '6px 0 0';
    tip.style.fontSize = '11px';
    tip.textContent = '演示模式：未在扩展环境中运行，以下为示例数据。';
    el('cookieList').before(tip);
  }
  await initSiteLine();
  await loadCookies(false);
  updateSlimBtn();

  // 服务在线时用 cookie_pool.py 的真实字段模板校正白名单
  fetchStatus()
    .then((info) => {
      const fields = info && info.login_fields;
      if (!Array.isArray(fields) || !fields.length) return;
      const changed = fields.join('|') !== state.loginFields.join('|');
      state.loginFields = fields;
      if (changed && state.slim) {
        applySelection();
        renderList();
        renderStats();
      }
      updateSlimBtn();
    })
    .catch(() => {});

  const initialPane = new URLSearchParams(location.search).get('pane');
  if (initialPane) switchTab(initialPane);
})();
