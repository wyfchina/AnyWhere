// P3.2 Slice C2 验收证据采集：CSV 回写失败待同步状态落库 + 汇总/预览如实返回 + 库内重试回写
// 运行环境：隔离工程库 + 隔离案例副本（p3c2_verify），后端 http://127.0.0.1:8012
// 依赖：playwright-core（需在含 node_modules 的目录内运行）；CSV 路径由环境变量 C2_CSV_PATH 指定
// 原则：未验证项一律记 FAIL / INFO，不记 PASS。
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

const OUT = path.resolve(process.env.C2_OUT ?? 'evidence_p3c2');
fs.mkdirSync(OUT, { recursive: true });
const PORT = Number(process.env.C2_PORT ?? 8012);
const BASE = `http://127.0.0.1:${PORT}/`;
const PROJECT = 'sandbox_24w';
const SCEN = 'Anylo_Sandbox_24W_SIM';
const API = `http://127.0.0.1:${PORT}/api/projects/${PROJECT}/scenarios/${SCEN}`;
const TABLE = 'demand_orders';
const CSV = process.env.C2_CSV_PATH;
if (!CSV) {
  console.error('缺少环境变量 C2_CSV_PATH（隔离案例 base/customer_demand_orders.csv 的绝对路径）');
  process.exit(2);
}

const steps = [];
const consoleErrors = [];
const pageErrors = [];

function record(gate, name, ok, detail) {
  steps.push({ gate, name, ok: Boolean(ok), detail: detail ?? null });
  console.log(`${ok ? 'PASS' : 'FAIL'} | [${gate}] ${name} | ${detail ? JSON.stringify(detail).slice(0, 400) : ''}`);
}
function note(gate, name, detail) {
  steps.push({ gate, name, ok: null, detail: detail ?? null });
  console.log(`INFO | [${gate}] ${name} | ${detail ? JSON.stringify(detail).slice(0, 400) : ''}`);
}
async function guard(gate, name, fn) {
  try {
    await fn();
  } catch (err) {
    record(gate, name, false, { error: String(err && err.message ? err.message : err) });
  }
}

async function launch() {
  const attempts = [{ channel: 'msedge', headless: true }, { headless: true }];
  let lastErr;
  for (const a of attempts) {
    try {
      return await chromium.launch(a);
    } catch (e) {
      lastErr = e;
    }
  }
  throw lastErr;
}

async function shot(page, name) {
  const file = path.join(OUT, name);
  await page.screenshot({ path: file, fullPage: false });
  return file;
}

async function bodyText(page) {
  return page.evaluate(() => document.body.innerText);
}

async function apiGet(suffix) {
  const res = await fetch(`${API}${suffix}`);
  if (!res.ok) throw new Error(`GET ${suffix} -> ${res.status}`);
  return res.json();
}

async function apiPost(suffix) {
  const res = await fetch(`${API}${suffix}`, { method: 'POST' });
  const text = await res.text();
  return { status: res.status, body: text.slice(0, 300) };
}

async function summaryEntry(table) {
  const summary = await apiGet('/tables-summary');
  return summary.tables.find((t) => t.table_name === table) ?? null;
}

async function previewAll() {
  return apiGet(`/tables/${TABLE}?limit=2000`);
}

function findRow(pv, traceId) {
  return (pv.rows ?? []).find((r) => String(r.trace_id) === String(traceId)) ?? null;
}

function setReadOnly(file, readOnly) {
  fs.chmodSync(file, readOnly ? 0o444 : 0o666);
}

function fileHash(file) {
  return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

/** 在 CSV 中按 keyCol=key 定位行，返回 valueCol 的原始字符串（简单 CSV，无嵌套引号）。 */
function csvLookup(text, keyCol, key, valueCol) {
  const lines = text.split(/\r?\n/).filter((l) => l.length > 0);
  if (lines.length < 2) return null;
  const header = lines[0].split(',');
  const ki = header.indexOf(keyCol);
  const vi = header.indexOf(valueCol);
  if (ki < 0 || vi < 0) return null;
  for (const line of lines.slice(1)) {
    const cells = line.split(',');
    if (cells[ki] === String(key)) return cells[vi];
  }
  return null;
}

async function openProject(page) {
  await page.goto(BASE, { waitUntil: 'networkidle' });
  const sel = page.locator('select[aria-label="选择工程"]');
  await sel.waitFor({ timeout: 20000 });
  const current = await sel.inputValue();
  if (current !== PROJECT) {
    await sel.selectOption(PROJECT);
    await page.waitForTimeout(1500);
  }
}

async function enterStudio(page) {
  await page.getByRole('button', { name: /模型数据与校准/ }).first().click();
  await page.waitForSelector('text=业务对象', { timeout: 20000 });
  await page.waitForTimeout(1200);
}

function treeItem(page, label) {
  return page.locator(`button[title^="${label}｜"]`).first();
}

async function openDemandOrders(page) {
  await treeItem(page, '客户订单与需求').click();
  await page.waitForTimeout(2000);
}

async function ensureEditMode(page) {
  if (await page.getByRole('button', { name: '新增行' }).count()) return;
  const enter = page.getByRole('button', { name: '开启在线编辑' });
  if (await enter.count()) {
    await enter.click();
    await page.waitForTimeout(2500);
  }
}

async function setWriteBack(page, want) {
  const cb = page.locator('label:has-text("同时回写案例") input[type="checkbox"]').first();
  if (!(await cb.count())) return false;
  if (want) await cb.check();
  else await cb.uncheck();
  await page.waitForTimeout(300);
  return true;
}

async function cellValue(page, row, col) {
  const cell = page.locator(`[data-cell="${row}|${col}"]`).first();
  const input = cell.locator('input');
  if (await input.count()) return (await input.first().inputValue()).trim();
  return (await cell.innerText()).trim();
}

async function fillCell(page, row, col, value) {
  const input = page.locator(`[data-cell="${row}|${col}"] input`).first();
  await input.click();
  await input.fill(value);
  await page.waitForTimeout(400);
}

async function clickSave(page) {
  await page.getByRole('button', { name: '保存入库', exact: true }).click();
  await page.waitForTimeout(3500);
}

async function expandPanel(page) {
  const expand = page.getByRole('button', { name: '查看', exact: true });
  if (await expand.count()) {
    await expand.first().click();
    await page.waitForTimeout(600);
  }
}

const browser = await launch();
const context = await browser.newContext({ viewport: { width: 1680, height: 1050 } });
const page = await context.newPage();
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text());
});
page.on('pageerror', (err) => pageErrors.push(String(err)));

let traceId = null;

try {
  // ------------------------------------------------------------------
  // C2-1 干净态：汇总如实返回未同步、界面无失败徽标
  // ------------------------------------------------------------------
  await guard('C2-1', '打开工程与数据工坊', async () => {
    await openProject(page);
    await enterStudio(page);
    await openDemandOrders(page);
    record('C2-1', '客户订单与需求表可打开', true, null);
  });

  await guard('C2-1', '干净态核对', async () => {
    const text = await bodyText(page);
    record('C2-1', '状态条显示「已同步」', text.includes('已同步') && !text.includes('CSV 待同步'), null);
    record('C2-1', '工具栏无「CSV 回写失败 · 待同步」徽标', !text.includes('CSV 回写失败 · 待同步'), null);
    const treeText = await treeItem(page, '客户订单与需求').innerText();
    record('C2-1', '对象树无「回写失败」/「待回写」徽标', !treeText.includes('回写失败') && !treeText.includes('待回写'), {
      treeText,
    });
    const entry = await summaryEntry(TABLE);
    record(
      'C2-1',
      '汇总接口干净态（pending=false / error=null / attempts=0 / last_attempt=null / locally_edited=false）',
      entry &&
        entry.csv_sync_pending === false &&
        entry.csv_sync_error === null &&
        entry.csv_sync_attempts === 0 &&
        entry.csv_sync_last_attempt_at === null &&
        entry.locally_edited === false,
      entry,
    );
    await shot(page, '01-clean-state.png');
  });

  // ------------------------------------------------------------------
  // C2-2 故障注入保存：工程库已保存、CSV 待同步状态落库并如实返回
  // ------------------------------------------------------------------
  await guard('C2-2', '注入写盘失败并保存', async () => {
    await ensureEditMode(page);
    traceId = await cellValue(page, 0, 'trace_id');
    const pvBefore = await previewAll();
    const rowBefore = findRow(pvBefore, traceId);
    const csvHashBefore = fileHash(CSV);
    setReadOnly(CSV, true);
    const cbOk = await setWriteBack(page, true);
    record('C2-2', '存在「同时回写案例 CSV」复选框并已勾选', cbOk, null);
    await fillCell(page, 0, 'order_qty', '4242');
    await clickSave(page);

    const text = await bodyText(page);
    record('C2-2', '状态条显示「工程库已保存，CSV 待同步」', text.includes('工程库已保存，CSV 待同步'), null);
    record(
      'C2-2',
      '状态条显示失败原因（真实文件系统拒绝）',
      text.includes('WinError') || text.includes('拒绝') || text.includes('Permission'),
      null,
    );
    record('C2-2', '状态条显示「第 1 次失败」', text.includes('第 1 次失败'), null);
    record('C2-2', '状态条显示「最近尝试」时间', text.includes('最近尝试'), null);
    record('C2-2', '工具栏出现「CSV 回写失败 · 待同步」徽标', text.includes('CSV 回写失败 · 待同步'), null);
    const treeText = await treeItem(page, '客户订单与需求').innerText();
    record('C2-2', '对象树出现红色「回写失败」徽标', treeText.includes('回写失败'), { treeText });

    const entry = await summaryEntry(TABLE);
    record(
      'C2-2',
      '汇总如实返回 pending=true / attempts=1 / error 非空 / last_attempt 非空 / locally_edited=true',
      entry &&
        entry.csv_sync_pending === true &&
        entry.csv_sync_attempts === 1 &&
        typeof entry.csv_sync_error === 'string' &&
        entry.csv_sync_error.length > 0 &&
        entry.csv_sync_last_attempt_at !== null &&
        entry.locally_edited === true,
      entry,
    );

    const pvAfter = await previewAll();
    const rowAfter = findRow(pvAfter, traceId);
    record(
      'C2-2',
      '工程库已保存（该行 order_qty 已变为 4242）',
      rowAfter !== null && Number(rowAfter.order_qty) === 4242,
      { traceId, before: rowBefore && rowBefore.order_qty, after: rowAfter && rowAfter.order_qty },
    );
    record('C2-2', '案例 CSV 未被改动（写盘失败未截断原文件）', fileHash(CSV) === csvHashBefore, null);
    await shot(page, '02-write-failure-pending.png');
  });

  // ------------------------------------------------------------------
  // C2-3 刷新后状态仍在（跨会话/交接）+ 无草稿时按钮分流
  // ------------------------------------------------------------------
  await guard('C2-3', '刷新后状态仍在', async () => {
    await page.reload({ waitUntil: 'networkidle' });
    await openProject(page);
    await enterStudio(page);
    await openDemandOrders(page);
    const text = await bodyText(page);
    record('C2-3', '刷新后状态条仍显示待同步', text.includes('工程库已保存，CSV 待同步'), null);
    record('C2-3', '刷新后工具栏徽标仍在', text.includes('CSV 回写失败 · 待同步'), null);
    const treeText = await treeItem(page, '客户订单与需求').innerText();
    record('C2-3', '刷新后对象树仍显示「回写失败」', treeText.includes('回写失败'), { treeText });
    record(
      'C2-3',
      '无草稿改动时按钮为「从工程库重试回写」',
      (await page.getByRole('button', { name: '从工程库重试回写' }).count()) === 1,
      null,
    );
    record(
      'C2-3',
      '此时不出现「保存并回写 CSV」',
      (await page.getByRole('button', { name: '保存并回写 CSV' }).count()) === 0,
      null,
    );
    await shot(page, '03-after-reload-persisted.png');
  });

  // ------------------------------------------------------------------
  // C2-4 库内重试回写成功：状态清除、工程库不变、CSV 与库一致
  // ------------------------------------------------------------------
  await guard('C2-4', '库内重试回写成功', async () => {
    const pvBefore = await previewAll();
    setReadOnly(CSV, false);
    await page.getByRole('button', { name: '从工程库重试回写' }).click();
    await page.waitForTimeout(3500);

    const text = await bodyText(page);
    record('C2-4', '状态条回到「已同步」', text.includes('已同步') && !text.includes('CSV 待同步'), null);
    record('C2-4', '工具栏失败徽标消失', !text.includes('CSV 回写失败 · 待同步'), null);
    const treeText = await treeItem(page, '客户订单与需求').innerText();
    record('C2-4', '对象树徽标消失', !treeText.includes('回写失败') && !treeText.includes('待回写'), { treeText });

    const entry = await summaryEntry(TABLE);
    record(
      'C2-4',
      '汇总回到干净态（pending=false / attempts=0 / error=null / locally_edited=false）',
      entry &&
        entry.csv_sync_pending === false &&
        entry.csv_sync_attempts === 0 &&
        entry.csv_sync_error === null &&
        entry.csv_sync_last_attempt_at === null &&
        entry.locally_edited === false,
      entry,
    );

    const pvAfter = await previewAll();
    record(
      'C2-4',
      '工程库数据未被改动（重试只写 CSV）',
      pvAfter.total_rows === pvBefore.total_rows && JSON.stringify(pvAfter.rows) === JSON.stringify(pvBefore.rows),
      { total_rows: pvAfter.total_rows },
    );

    const csvText = fs.readFileSync(CSV, 'utf-8');
    const csvQty = csvLookup(csvText, 'trace_id', traceId, 'order_qty');
    record('C2-4', '案例 CSV 已与库内一致（该行 order_qty=4242）', Number(csvQty) === 4242, {
      traceId,
      csvQty,
    });
    await shot(page, '04-resync-success.png');
  });

  // ------------------------------------------------------------------
  // C2-5 仅库内修改（不勾回写）：黄色「待回写」与红色「回写失败」区分
  // ------------------------------------------------------------------
  await guard('C2-5', '仅库内修改（不勾回写）', async () => {
    await ensureEditMode(page);
    await setWriteBack(page, false);
    await fillCell(page, 0, 'order_qty', '4343');
    await clickSave(page);

    const text = await bodyText(page);
    record('C2-5', '状态条显示「仅库内修改（待回写 CSV）」', text.includes('仅库内修改（待回写 CSV）'), null);
    record('C2-5', '工具栏显示黄色「待回写 CSV」', text.includes('待回写 CSV'), null);
    record('C2-5', '不出现红色失败徽标', !text.includes('CSV 回写失败 · 待同步'), null);
    const treeText = await treeItem(page, '客户订单与需求').innerText();
    record('C2-5', '对象树显示「待回写」而非「回写失败」', treeText.includes('待回写') && !treeText.includes('回写失败'), {
      treeText,
    });
    const entry = await summaryEntry(TABLE);
    record(
      'C2-5',
      '汇总 locally_edited=true 且 pending=false',
      entry && entry.locally_edited === true && entry.csv_sync_pending === false,
      entry,
    );
    record(
      'C2-5',
      '无草稿改动时按钮为「从工程库重试回写」',
      (await page.getByRole('button', { name: '从工程库重试回写' }).count()) === 1,
      null,
    );
    await shot(page, '05-locally-edited-only.png');
  });

  // ------------------------------------------------------------------
  // C2-6 有草稿改动时按钮分流为「保存并回写 CSV」，点击后保存并回写成功
  // ------------------------------------------------------------------
  await guard('C2-6', '草稿路径分流', async () => {
    await fillCell(page, 0, 'order_qty', '4444');
    record(
      'C2-6',
      '有草稿改动时按钮切换为「保存并回写 CSV」',
      (await page.getByRole('button', { name: '保存并回写 CSV' }).count()) === 1,
      null,
    );
    record(
      'C2-6',
      '此时不出现「从工程库重试回写」',
      (await page.getByRole('button', { name: '从工程库重试回写' }).count()) === 0,
      null,
    );
    await shot(page, '06-draft-retry-label.png');

    await page.getByRole('button', { name: '保存并回写 CSV' }).click();
    await page.waitForTimeout(3500);
    const text = await bodyText(page);
    record('C2-6', '草稿路径保存并回写成功后回到「已同步」', text.includes('已同步') && !text.includes('待回写 CSV'), null);
    const entry = await summaryEntry(TABLE);
    record(
      'C2-6',
      '汇总回到干净态',
      entry && entry.locally_edited === false && entry.csv_sync_pending === false,
      entry,
    );
    const csvText = fs.readFileSync(CSV, 'utf-8');
    const csvQty = csvLookup(csvText, 'trace_id', traceId, 'order_qty');
    record('C2-6', '案例 CSV 已回写草稿值 4444', Number(csvQty) === 4444, { traceId, csvQty });
    await shot(page, '07-draft-save-writeback.png');
  });

  // ------------------------------------------------------------------
  // C2-7 失败次数递增 + 重试仍失败 + 恢复后成功
  // ------------------------------------------------------------------
  await guard('C2-7', '失败次数递增', async () => {
    setReadOnly(CSV, true);
    await setWriteBack(page, true);
    await fillCell(page, 0, 'order_qty', '4545');
    await clickSave(page);

    let entry = await summaryEntry(TABLE);
    record('C2-7', '再次失败后状态落库且次数=1', entry && entry.csv_sync_pending === true && entry.csv_sync_attempts === 1, entry);

    await page.getByRole('button', { name: '从工程库重试回写' }).click();
    await page.waitForTimeout(3500);
    entry = await summaryEntry(TABLE);
    record('C2-7', '库内重试仍失败后次数递增到 2', entry && entry.csv_sync_pending === true && entry.csv_sync_attempts === 2, entry);
    const text = await bodyText(page);
    record('C2-7', '状态条显示「第 2 次失败」', text.includes('第 2 次失败'), null);
    await shot(page, '08-attempts-increment.png');

    setReadOnly(CSV, false);
    await page.getByRole('button', { name: '从工程库重试回写' }).click();
    await page.waitForTimeout(3500);
    entry = await summaryEntry(TABLE);
    record(
      'C2-7',
      '恢复可写后重试成功并清除状态',
      entry && entry.csv_sync_pending === false && entry.csv_sync_attempts === 0 && entry.locally_edited === false,
      entry,
    );
    const csvText = fs.readFileSync(CSV, 'utf-8');
    const csvQty = csvLookup(csvText, 'trace_id', traceId, 'order_qty');
    record('C2-7', '案例 CSV 已含库内值 4545', Number(csvQty) === 4545, { traceId, csvQty });
  });

  // ------------------------------------------------------------------
  // C2-8 阻断（422）不写状态、不动 CSV、不写库
  // ------------------------------------------------------------------
  await guard('C2-8', '阻断保存不产生待同步状态', async () => {
    setReadOnly(CSV, true);
    const csvHashBefore = fileHash(CSV);
    const pvBefore = await previewAll();
    await setWriteBack(page, true);
    await fillCell(page, 0, 'trace_id', '');
    await clickSave(page);
    await expandPanel(page);

    const text = await bodyText(page);
    record(
      'C2-8',
      '界面提示保存被服务端阻断',
      text.includes('保存已被服务端阻断') || text.includes('已阻止写入'),
      null,
    );
    const entry = await summaryEntry(TABLE);
    record(
      'C2-8',
      '阻断后不产生待同步状态（pending=false / attempts=0）',
      entry && entry.csv_sync_pending === false && entry.csv_sync_attempts === 0,
      entry,
    );
    record('C2-8', '案例 CSV 未被改动', fileHash(CSV) === csvHashBefore, null);
    const pvAfter = await previewAll();
    record(
      'C2-8',
      '工程库数据未变',
      pvAfter.total_rows === pvBefore.total_rows && JSON.stringify(pvAfter.rows) === JSON.stringify(pvBefore.rows),
      { total_rows: pvAfter.total_rows },
    );
    await shot(page, '09-blocked-422.png');

    const discard = page.getByRole('button', { name: '放弃改动' });
    if (await discard.count()) {
      await discard.first().click();
      await page.waitForTimeout(800);
    }
    setReadOnly(CSV, false);
  });

  // ------------------------------------------------------------------
  // C2-9 接口保护：409 / 400
  // ------------------------------------------------------------------
  await guard('C2-9', '重试接口保护', async () => {
    const r409 = await apiPost('/tables/products/csv-resync');
    record('C2-9', '无待同步差异的表返回 409', r409.status === 409, r409);
    const r400 = await apiPost('/tables/production_shift_tiers/csv-resync');
    record('C2-9', 'Q8-A 独立库表返回 400', r400.status === 400, r400);
    const rUnknown = await apiPost('/tables/not_a_table/csv-resync');
    record('C2-9', '未知表名返回 400', rUnknown.status === 400, rUnknown);
  });

  note('C2-x', '保存成功后网格仍显示提交前草稿（服务端归一化值需刷新可见）', {
    说明: '既有保存流程行为，本轮未改动；C2-2 / C2-6 的截图可见该现象',
  });
} finally {
  const pass = steps.filter((s) => s.ok === true).length;
  const fail = steps.filter((s) => s.ok === false).length;
  const info = steps.filter((s) => s.ok === null).length;
  const summary = {
    collected_at: new Date().toISOString(),
    base_url: BASE,
    project: PROJECT,
    scenario: SCEN,
    table: TABLE,
    csv_path: CSV,
    pass,
    fail,
    info,
    consoleErrors,
    pageErrors,
    steps,
  };
  fs.writeFileSync(path.join(OUT, 'ui-evidence-p3c2.json'), JSON.stringify(summary, null, 2), 'utf-8');
  console.log(
    `\n=== 汇总：PASS ${pass} / FAIL ${fail} / INFO ${info}；consoleErrors=${consoleErrors.length} pageErrors=${pageErrors.length}`,
  );
  await browser.close();
}
