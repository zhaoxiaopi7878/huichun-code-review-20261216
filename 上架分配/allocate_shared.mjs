import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { FileBlob, SpreadsheetFile } from 'file:///C:/Users/Administrator/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs';

const FLOW = path.resolve(fileURLToPath(new URL('..', import.meta.url)));
const cfg = JSON.parse(fs.readFileSync(path.join(FLOW, 'config.json'), 'utf8'));
const stateFile = path.join(FLOW, 'state', 'scan-state.json');
const runStamp = new Date().toISOString().replace(/[:.]/g, '-');
const resultFile = path.join(FLOW, 'results', `任务扫描_${runStamp}.csv`);
const state = fs.existsSync(stateFile) ? JSON.parse(fs.readFileSync(stateFile, 'utf8')) : { tasks: {}, lastScan: null };
const NODE = process.execPath;
const PNPM = 'C:/Users/Administrator/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/pnpm/bin/pnpm.cjs';
function csvParse(text) { const rows=[]; let row=[], cell='', quoted=false; for(let i=0;i<text.length;i++){const c=text[i]; if(quoted){if(c==='"'&&text[i+1]==='"'){cell+='"';i++;} else if(c==='"') quoted=false; else cell+=c;} else if(c==='"') quoted=true; else if(c===','){row.push(cell);cell='';} else if(c==='\n'){row.push(cell);rows.push(row);row=[];cell='';} else if(c!=='\r') cell+=c;} if(cell!==''||row.length){row.push(cell);rows.push(row);} return rows; }
function onlineCall(tool, args) { const r=spawnSync(NODE,[PNPM,'dlx','mcporter@0.8.1','call',`sheet-mcp.${tool}`,'--output','json','--args',JSON.stringify(args)],{encoding:'utf8',windowsHide:true}); if(r.status!==0) throw Error(`${tool} failed\n${r.stdout}\n${r.stderr}`); return JSON.parse(r.stdout.trim()); }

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
  const rows = csvParse(String(taskData.csv_data || '')); onlineRowCount = Math.max(0, rows.length - 1); for (const r of rows.slice(1)) if (r?.[0]) onlineIds.add(norm(r[0]));
}
const load = new Map();
if (!cfg.reassignExisting) {
  for (const old of Object.values(state.tasks || {})) {
    if (old.category && old.operator) {
      const key = `${old.category}|${old.operator}`;
      load.set(key, (load.get(key) || 0) + 1);
    }
  }
}
const candidates = [];
for (const root of cfg.scanRoots) {
  if (!fs.existsSync(root)) continue;
  const stack = fs.readdirSync(root, { withFileTypes: true }).filter(e => e.isDirectory() && !e.name.startsWith('_') && !(cfg.excludeTopLevel || []).includes(e.name)).map(e => path.join(root, e.name));
  while (stack.length) { const scanRoot = stack.pop(); const base = path.basename(scanRoot);
    const children = fs.readdirSync(scanRoot, { withFileTypes: true });
    for (const e of children) if (e.isDirectory() && !e.name.startsWith('_')) stack.push(path.join(scanRoot, e.name));
    const e = { isDirectory: () => true, name: base };
    const parsed = parseFolder(e.name); if (!parsed.categoryCode) continue;
    if (!parsed.sceneId) {
      const byName = [...scenes.values()].filter(s => s.name && e.name.includes(s.name)).sort((a, b) => b.name.length - a.name.length)[0];
      if (byName) parsed.sceneId = byName.id;
    }
    if (!parsed.sceneId) continue;
    const files = walk(scanRoot); if (!files.length) continue;
    const newest = files.reduce((a, b) => Math.max(a, b.ctime, b.mtime), 0);
    const id = taskId(scanRoot, base, files.map(x => [x.path, x.size, x.ctime, x.mtime]));
    const scene = scenes.get(parsed.sceneId); const people = scene ? (roster.get(scene.category) || []) : [];
    const previous = state.tasks[id];
    if (onlineIds.has(id)) continue;
    if (previous && previous.signature === String(newest) && !cfg.includeUnchanged) continue;
    let chosen = '';
    if (people.length) {
      let best = Infinity;
      for (const person of people) {
        const count = load.get(`${scene.category}|${person}`) || 0;
        if (count < best) { best = count; chosen = person; }
      }
      load.set(`${scene.category}|${chosen}`, (load.get(`${scene.category}|${chosen}`) || 0) + 1);
    }
    candidates.push({ taskId: id, productCode: parsed.categoryCode, sceneId: parsed.sceneId, sceneName: scene?.name || parsed.sceneNameHint, category: scene?.category || '', operator: chosen, createDate: new Date(Math.min(...files.map(x => x.ctime))).toISOString(), latestChange: new Date(newest).toISOString(), listingStatus: '未上架', uploadCompletedAt: '', allocationStatus: scene && people.length ? '已分配' : '待补规则', taskPath: scanRoot, hyperlink: link(scanRoot), signature: String(newest) });
  }
}
for (const row of candidates) state.tasks[row.taskId] = row;
state.lastScan = new Date().toISOString(); fs.writeFileSync(stateFile, JSON.stringify(state, null, 2), 'utf8');
const headers = ['唯一任务标识','品类编码','主营品类','场景ID','场景名称','运营人员','任务创建日期','最近变更日期','是否上架','上架完成时间','分配状态','任务路径','可点击超链接'];
const lines = [headers.join(',')]; for (const r of candidates) lines.push([r.taskId,r.productCode,r.category,r.sceneId,r.sceneName,r.operator,r.createDate,r.latestChange,r.listingStatus,r.uploadCompletedAt,r.allocationStatus,r.taskPath,`=HYPERLINK("${r.hyperlink}","打开任务")`].map(csv).join(','));
fs.writeFileSync(resultFile, '\ufeff' + lines.join('\n'), 'utf8');
if (cfg.onlineWrite && cfg.onlineFileUrl && candidates.length) {
  const rows = candidates.map(r => [r.taskId,r.productCode,r.category,r.sceneId,r.sceneName,r.operator,r.createDate.slice(0,10),r.latestChange,r.listingStatus,r.uploadCompletedAt,r.allocationStatus,`=HYPERLINK("${r.hyperlink}","${r.taskPath}")`,`=HYPERLINK("${r.hyperlink}","打开任务")`,'已完成\\1114'].map(csv).join(',')).join('\n');
  onlineCall('set_range_value_by_csv', { file_url: cfg.onlineFileUrl, sheet_id: cfg.onlineSheets.task, start_row: onlineRowCount + 1, start_col: 0, csv_data: rows });
}
console.log(JSON.stringify({ scanRoots: cfg.scanRoots, scanned: candidates.length, resultFile, stateFile, onlineWrite: cfg.onlineWrite }, null, 2));
