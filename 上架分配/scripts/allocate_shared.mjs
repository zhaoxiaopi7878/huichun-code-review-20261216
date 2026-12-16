import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { FileBlob, SpreadsheetFile } from 'file:///C:/Users/Administrator/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs';

const FLOW = path.resolve(fileURLToPath(new URL('..', import.meta.url)));
const cfg = JSON.parse(fs.readFileSync(path.join(FLOW, 'config.json'), 'utf8'));
const stateFile = path.join(FLOW, 'state', 'scan-state.json');
const cursorFile = path.join(FLOW, 'state', 'allocation-cursor.json');
const lockDir = path.join(FLOW, 'state', 'allocation.lock');
const lockTimeoutMs = 30 * 60 * 1000;
let lockOwned = false;
function releaseLock() {
  if (!lockOwned) return;
  try { fs.rmSync(lockDir, { recursive: true, force: true }); } catch {}
  lockOwned = false;
}
try {
  fs.mkdirSync(lockDir);
  lockOwned = true;
  fs.writeFileSync(path.join(lockDir, 'owner.json'), JSON.stringify({ host: process.env.COMPUTERNAME || '', user: process.env.USERNAME || '', pid: process.pid, startedAt: new Date().toISOString() }), 'utf8');
  process.on('exit', releaseLock);
  process.on('SIGINT', () => { releaseLock(); process.exit(130); });
} catch (err) {
  if (err.code !== 'EEXIST') throw err;
  let age = 0;
  try { age = Date.now() - fs.statSync(lockDir).mtimeMs; } catch {}
  if (age > lockTimeoutMs) {
    fs.rmSync(lockDir, { recursive: true, force: true });
    fs.mkdirSync(lockDir);
    lockOwned = true;
    fs.writeFileSync(path.join(lockDir, 'owner.json'), JSON.stringify({ host: process.env.COMPUTERNAME || '', user: process.env.USERNAME || '', pid: process.pid, startedAt: new Date().toISOString(), recovered: true }), 'utf8');
    process.on('exit', releaseLock);
  } else {
    let owner = {};
    try { owner = JSON.parse(fs.readFileSync(path.join(lockDir, 'owner.json'), 'utf8')); } catch {}
    console.error(`已有电脑正在执行自动分配（${owner.host || '未知主机'}），请稍后再试。`);
    process.exitCode = 2;
    process.exit();
  }
}
const runStamp = new Date().toISOString().replace(/[:.]/g, '-');
const resultFile = path.join(FLOW, 'results', `任务扫描_${runStamp}.csv`);
const state = fs.existsSync(stateFile) ? JSON.parse(fs.readFileSync(stateFile, 'utf8')) : { tasks: {}, lastScan: null };
const cursor = fs.existsSync(cursorFile) ? JSON.parse(fs.readFileSync(cursorFile, 'utf8')) : {};
const lastScanMs = Date.parse(state.lastScan || '') || 0;
const NODE = cfg.nodeExe || path.join(FLOW, 'runtime', 'node', 'bin', 'node.exe');
const PNPM = cfg.pnpmExe || path.join(FLOW, 'runtime', 'node', 'node_modules', 'pnpm', 'bin', 'pnpm.cjs');
function csvParse(text) { const rows=[]; let row=[], cell='', quoted=false; for(let i=0;i<text.length;i++){const c=text[i]; if(quoted){if(c==='"'&&text[i+1]==='"'){cell+='"';i++;} else if(c==='"') quoted=false; else cell+=c;} else if(c==='"') quoted=true; else if(c===','){row.push(cell);cell='';} else if(c==='\n'){row.push(cell);rows.push(row);row=[];cell='';} else if(c!=='\r') cell+=c;} if(cell!==''||row.length){row.push(cell);rows.push(row);} return rows; }
function onlineCall(tool, args) {
  const r=spawnSync(NODE,[PNPM,'dlx','mcporter@0.8.1','call',`sheet-mcp.${tool}`,'--output','json','--args',JSON.stringify(args)],{encoding:'utf8',windowsHide:true});
  if(r.status!==0) throw Error(`${tool} failed\n${r.stdout}\n${r.stderr}`);
  let out;
  try { out = JSON.parse(r.stdout.trim()); } catch (err) { throw Error(`${tool} returned invalid JSON\n${r.stdout}\n${r.stderr}`); }
  if (out?.error) throw Error(`${tool} returned an API error: ${typeof out.error === 'string' ? out.error : JSON.stringify(out.error)}`);
  return out;
}

function norm(v) { return String(v ?? '').replace(/\s+/g, ' ').trim(); }
function csv(v) { const s = String(v ?? ''); return /[",\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s; }
function link(p) { return `file://${p.replaceAll('\\', '/').replace(/^file:\/\//, '')}`; }
function taskId(root, name, files) { return crypto.createHash('sha256').update(JSON.stringify([root, name, files])).digest('hex').slice(0, 24); }
function parseFolder(name) {
  const code = (name.match(/^(YP-[A-Za-z0-9-]+)/) || [])[1] || '';
  const sceneId = (name.match(/(CJ\d{7})/i) || [])[1]?.toUpperCase() || '';
  return { categoryCode: code, sceneId, sceneNameHint: norm(name.replace(code, '').replace(sceneId, '').replace(/^[_\-\s]+|[_\-\s]+$/g, '')) };
}
async function loadRules() {
  if (cfg.onlineWrite && cfg.onlineFileUrl) {
    const sc = onlineCall('get_cell_data', { file_url: cfg.onlineFileUrl, sheet_id: cfg.onlineSheets.sceneConfig, start_row: 0, start_col: 0, end_row: 2000, end_col: 2, return_csv: true });
    const rr = onlineCall('get_cell_data', { file_url: cfg.onlineFileUrl, sheet_id: cfg.onlineSheets.roster, start_row: 0, start_col: 0, end_row: 1000, end_col: 1, return_csv: true });
    const scenes = new Map(), roster = new Map();
    for (const r of csvParse(String(sc.csv_data || '')).slice(1)) { const category=norm(r?.[0]), id=norm(r?.[1]), name=norm(r?.[2]); if(category&&id) scenes.set(id,{category,id,name}); }
    for (const r of csvParse(String(rr.csv_data || '')).slice(1)) { const category=norm(r?.[0]), person=norm(r?.[1]); if(category&&person) roster.set(category,[...(roster.get(category)||[]),person]); }
    return { scenes, roster };
  }
  const wb = await SpreadsheetFile.importXlsx(await FileBlob.load(cfg.ruleWorkbook));
  const sceneRows = wb.worksheets.getItem('主营品类及场景').getUsedRange().values;
  const rosterRows = wb.worksheets.getItem('运营名单').getUsedRange().values;
  const scenes = new Map(), roster = new Map();
  for (const r of sceneRows.slice(1)) { const category = norm(r?.[0]), id = norm(r?.[1]), name = norm(r?.[2]); if (category && id) scenes.set(id, { category, id, name }); }
  for (const r of rosterRows.slice(1)) { const category = norm(r?.[0]), person = norm(r?.[1]); if (category && person) roster.set(category, [...(roster.get(category) || []), person]); }
  return { scenes, roster };
}
function walk(folder) {
  const out = []; const stack = [folder];
  while (stack.length) { const d = stack.pop(); for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (e.name === 'Thumbs.db') continue; const p = path.join(d, e.name); if (e.isDirectory()) { if (!e.name.startsWith('_')) stack.push(p); } else { const s = fs.statSync(p); out.push({ path: p, ctime: s.birthtimeMs, mtime: s.mtimeMs, size: s.size }); } } }
  return out;
}
const { scenes, roster } = await loadRules();
let onlineIds = new Set(); let onlineRowCount = 0;
if (cfg.onlineWrite && cfg.onlineFileUrl) {
  const taskData = onlineCall('get_cell_data', { file_url: cfg.onlineFileUrl, sheet_id: cfg.onlineSheets.task, start_row: 0, start_col: 0, end_row: 5000, end_col: 13, return_csv: true });
  const rows = csvParse(String(taskData.csv_data || ''));
  // 接口会把请求范围内的尾部空白行一并返回，不能用 rows.length 作为追加行号。
  // 只取最后一行真实有内容的记录，避免新任务被写到几千行以后。
  let lastDataRow = 0;
  rows.forEach((r, i) => { if (r.some(cell => norm(cell))) lastDataRow = i; });
  onlineRowCount = lastDataRow;
  for (const r of rows.slice(1)) if (r?.[0]) onlineIds.add(norm(r[0]));
}
const candidates = [];
for (const root of cfg.scanRoots) {
  if (!fs.existsSync(root)) continue;
  const stack = fs.readdirSync(root, { withFileTypes: true }).filter(e => e.isDirectory() && !e.name.startsWith('_') && !(cfg.excludeTopLevel || []).includes(e.name)).map(e => path.join(root, e.name));
  while (stack.length) { const scanRoot = stack.pop(); const base = path.basename(scanRoot);
    const children = fs.readdirSync(scanRoot, { withFileTypes: true });
    for (const e of children) if (e.isDirectory() && !e.name.startsWith('_')) stack.push(path.join(scanRoot, e.name));
    const e = { isDirectory: () => true, name: base };
    const parsed = parseFolder(e.name);
    // 场景目录有时只写 CJ 场景号（例如 CJ0000255_首饰_01），从上级品类目录继承 YP 编码。
    if (!parsed.categoryCode) parsed.categoryCode = (scanRoot.match(/(?:^|[\\/])(YP-[A-Za-z0-9-]+)(?:[\\/]|$)/i) || [])[1] || '';
    if (!parsed.categoryCode) continue;
    if (!parsed.sceneId) {
      const byName = [...scenes.values()].filter(s => s.name && e.name.includes(s.name)).sort((a, b) => b.name.length - a.name.length)[0];
      if (byName) parsed.sceneId = byName.id;
    }
    if (!parsed.sceneId) continue;
    const files = walk(scanRoot); if (!files.length) continue;
    const newest = files.reduce((a, b) => Math.max(a, b.ctime, b.mtime), 0);
    const known = Object.values(state.tasks || {}).find(x => x.taskPath === scanRoot);
    const id = known?.taskId || taskId(scanRoot, base, []);
    const scene = scenes.get(parsed.sceneId); const people = scene ? (roster.get(scene.category) || []) : [];
    const previous = state.tasks[id];
    // 增量规则：首次没有记录的任务允许进入；已有任务只有在上次扫描后发生变化才进入。
    // 已经写入在线任务表的任务永远跳过，避免重复分配。
    if (onlineIds.has(id)) continue;
    // 正常流程只分配首次出现的新任务；历史任务即使在线表缺行，也不自动补写。
    if (previous && cfg.onlyAllocateNew !== false) continue;
    if (previous && newest <= lastScanMs && !cfg.includeUnchanged) continue;
    let chosen = '';
    if (people.length) {
      const index = Number.isInteger(cursor[scene.category])
        ? cursor[scene.category] % people.length
        : 0;
      chosen = people[index];
      cursor[scene.category] = (index + 1) % people.length;
    }
    candidates.push({ taskId: id, productCode: parsed.categoryCode, sceneId: parsed.sceneId, sceneName: scene?.name || parsed.sceneNameHint, category: scene?.category || '', operator: chosen, createDate: new Date(Math.min(...files.map(x => x.ctime))).toISOString(), latestChange: new Date(newest).toISOString(), listingStatus: '未上架', uploadCompletedAt: '', allocationStatus: scene && people.length ? '已分配' : '待补规则', taskPath: scanRoot, hyperlink: link(scanRoot), signature: String(newest) });
  }
}
const headers = ['唯一任务标识','品类编码','主营品类','场景ID','场景名称','运营人员','任务创建日期','是否上架','上架完成时间','分配状态','任务路径','可点击链接','扫描来源','最近变更日期'];
const lines = [headers.join(',')]; for (const r of candidates) lines.push([r.taskId,r.productCode,r.category,r.sceneId,r.sceneName,r.operator,r.createDate.slice(0,10),r.listingStatus,r.uploadCompletedAt,r.allocationStatus,r.taskPath,`=HYPERLINK("${r.hyperlink}","打开任务")`,path.relative(cfg.scanRoots[0], r.taskPath),r.latestChange].map(csv).join(','));
fs.writeFileSync(resultFile, '\ufeff' + lines.join('\n'), 'utf8');
if (cfg.onlineWrite && cfg.onlineFileUrl && candidates.length) {
  // 腾讯文档接口对 CSV 字节数有限制；任务路径和 HYPERLINK 较长，按 5 条一批最稳妥。
  const batchSize = 5;
  for (let i = 0; i < candidates.length; i += batchSize) {
    const batch = candidates.slice(i, i + batchSize);
    const rows = batch.map(r => [r.taskId,r.productCode,r.category,r.sceneId,r.sceneName,r.operator,r.createDate.slice(0,10),r.listingStatus,r.uploadCompletedAt,r.allocationStatus,`=HYPERLINK("${r.hyperlink}","${r.taskPath}")`,`=HYPERLINK("${r.hyperlink}","打开任务")`,path.relative(cfg.scanRoots[0], r.taskPath),r.latestChange].map(csv).join(',')).join('\n');
    onlineCall('set_range_value_by_csv', { file_url: cfg.onlineFileUrl, sheet_id: cfg.onlineSheets.task, start_row: onlineRowCount + 1, start_col: 0, csv_data: rows });
    onlineRowCount += batch.length;
  }
  // 任务表会持续追加；同步扩大筛选范围，否则新追加的运营人员记录无法参与筛选。
  onlineCall('update_filter', {
    file_url: cfg.onlineFileUrl,
    sheet_id: cfg.onlineSheets.task,
    is_update_range: true,
    start_row: 0,
    start_col: 0,
    end_row: onlineRowCount,
    end_col: headers.length - 1,
  });
}
// 只有在线写入成功（或明确为离线演练）后才提交状态；写入失败时保留上次状态，下次会重试。
for (const row of candidates) state.tasks[row.taskId] = row;
state.lastScan = new Date().toISOString();
fs.writeFileSync(stateFile, JSON.stringify(state, null, 2), 'utf8');
fs.writeFileSync(cursorFile, JSON.stringify(cursor, null, 2), 'utf8');
console.log(JSON.stringify({ scanRoots: cfg.scanRoots, scanned: candidates.length, resultFile, stateFile, onlineWrite: cfg.onlineWrite }, null, 2));
