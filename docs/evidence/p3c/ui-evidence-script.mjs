// P3.2 Slice C1 验收证据采集：产线班次阶梯（production_shift_tiers）Q8-A 入库与在线编辑
// 运行环境：隔离工程库 + 隔离案例副本（p3c_verify），后端 http://127.0.0.1:8012
// 原则：未验证项一律记 FAIL / INFO，不记 PASS。
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('evidence_p3c');
fs.mkdirSync(OUT, { recursive: true });
const PORT = 8012;
const BASE = `http://127.0.0.1:${PORT}/`;
const PROJECT = 'sandbox_24w';
const SCEN = 'Anylo_Sandbox_24W_SIM';
const API = `http://127.0.0.1:${PORT}/api/projects/${PROJECT}/scenarios/${SCEN}`;
const TABLE = 'production_shift_tiers';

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

async function openShiftTiers(page) {
  await treeItem(page, '产线、加工与换型').click();
  await page.waitForTimeout(1500);
  await page.getByRole('button', { name: '产线班次阶梯与有效产能', exact: true }).click();
  await page.waitForTimeout(2000);
}

async function ensureEditMode(page) {
  if (await page.getByRole('button', { name: '新增行' }).count()) return;
  const enter = page.getByRole('button', { name: '开启在线编辑' });
  if (await enter.count()) {
    await enter.click();
    await page.waitForTimeout(1800);
  }
}

async function closeDrawer(page) {
  const btn = page.locator('button[title="关闭抽屉"]');
  if (await btn.count()) {
    await btn.first().click();
    await page.waitForTimeout(400);
  }
}

async function pickReference(page, rowIndex, col, query, code) {
  const cell = page.locator(`[data-cell="${rowIndex}|${col}"]`);
  const input = cell.locator('input');
  await input.click();
  await page.waitForTimeout(300);
  await input.fill(query);
  await page.waitForTimeout(500);
  const option = page.locator('ul li button', { hasText: code }).first();
  await option.click();
  await page.waitForTimeout(600);
  return input.inputValue();
}

const browser = await launch();
const context = await browser.newContext({ viewport: { width: 1680, height: 1050 } });
const page = await context.newPage();
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text());
});
page.on('pageerror', (err) => pageErrors.push(String(err)));

try {
  // ------------------------------------------------------------------
  // C1-1 子页签由只读 🔵 升为可编辑 🟢
  // ------------------------------------------------------------------
  await guard('C1-1', '打开工程与数据工坊', async () => {
    await openProject(page);
    await enterStudio(page);
    await openShiftTiers(page);
    record('C1-1', '第 4 子页签可打开', true, null);
  });

  await guard('C1-1', '只读说明已消失、进入可编辑态', async () => {
    const text = await bodyText(page);
    // 对象树图例始终渲染四级能力说明（含 🔵 文案），因此只判定「只读状态说明面板」独有的句子
    const pendingPanel =
      text.includes('本轮只读') ||
      text.includes('尚未建立库表') ||
      text.includes('只读展示状态');
    record('C1-1', '不再渲染只读状态说明面板（图例中的 🔵 文案属正常）', !pendingPanel, null);
    note('C1-1', '对象树图例仍包含 🔵「规范已登记 · 待入库接入」等级说明', {
      legend: text.includes('规范已登记 · 待入库接入'),
    });
    record(
      'C1-1',
      '编辑工具条可见（新增行 / 保存入库）',
      (await page.getByRole('button', { name: '新增行' }).count()) === 1 &&
        (await page.getByRole('button', { name: '保存入库', exact: true }).count()) === 1,
      null,
    );
    record('C1-1', '显示独立库表提示', text.includes('独立库表：无案例 CSV 映射'), null);
    record(
      'C1-1',
      '无「同时回写案例 CSV」复选框（该表无 CSV 映射）',
      (await page.locator('label:has-text("同时回写案例 CSV")').count()) === 0,
      null,
    );
    const summary = await apiGet('/tables-summary');
    const entry = summary.tables.find((t) => t.table_name === TABLE);
    record(
      'C1-1',
      '汇总接口如实返回 db_editable=true / in_registry=true / csv_file=null',
      entry && entry.db_editable === true && entry.in_registry === true && entry.csv_file === null,
      entry,
    );
    await shot(page, '01-shift-tiers-editable.png');
  });

  // ------------------------------------------------------------------
  // C1-2 新增行 + 外键下拉 + 布尔下拉
  // ------------------------------------------------------------------
  await guard('C1-2', '新增行并选择产线', async () => {
    await ensureEditMode(page);
    await page.getByRole('button', { name: '新增行' }).click();
    await page.waitForTimeout(900);
    const shown = await pickReference(page, 0, 'line_id', '苏州一号', 'LINE_SZ_1');
    record('C1-2', '外键下拉按中文名检索并写回规范编码', shown.includes('LINE_SZ_1'), { shown });
  });

  await guard('C1-2', '布尔字段渲染为是/否下拉', async () => {
    const sel = page.locator(`[data-cell="0|subcontract_allowed"] select`);
    const count = await sel.count();
    const options = count ? await sel.locator('option').allTextContents() : [];
    record(
      'C1-2',
      '允许委外为是/否下拉（含空值项）',
      count === 1 && options.includes('是') && options.includes('否') && options.includes('（空）'),
      { options },
    );
    await shot(page, '02-new-row-combobox-bool.png');
  });

  // ------------------------------------------------------------------
  // C1-3 抽屉提示（留空回填默认值 / 跨字段规则 / 5 天工作制 / 标定来源）
  // ------------------------------------------------------------------
  await guard('C1-3', '打开条件抽屉并核对提示', async () => {
    await page.locator('[data-cell="0|period_id"]').click();
    await page.waitForTimeout(1200);
    const text = await bodyText(page);
    record('C1-3', '抽屉徽标为 🟢 规范覆盖', text.includes('🟢') && text.includes('规范覆盖'), null);
    record('C1-3', '提示留空字段回填默认值', text.includes('留空字段将按规范字段模型回填默认值'), null);
    record('C1-3', '提示服务端跨字段规则', text.includes('服务端跨字段规则'), null);
    record('C1-3', '提示 5 天工作制', text.includes('5 天工作制'), null);
    record('C1-3', '提示系数来源 / 代表周 / 季节字段', text.includes('系数来源') && text.includes('代表周数量') && text.includes('季节'), null);
    await shot(page, '03-drawer-hints.png');
    await closeDrawer(page);
  });

  // ------------------------------------------------------------------
  // C1-4 保存：默认值回填落盘
  // ------------------------------------------------------------------
  await guard('C1-4', '保存入库并核对默认值回填', async () => {
    await page.getByRole('button', { name: '保存入库', exact: true }).click();
    await page.waitForTimeout(3000);
    const pv = await apiGet(`/tables/${TABLE}?limit=50`);
    const row = pv.rows[0] ?? null;
    record(
      'C1-4',
      '保存成功且服务端回填默认值落盘',
      pv.total_rows === 1 &&
        row &&
        row.period_id === 'DEFAULT' &&
        row.base_shifts === 2 &&
        row.max_shifts === 3 &&
        row.hours_per_shift_month === 192 &&
        row.calibrated_effective_cap_ratio === 0.94 &&
        row.subcontract_allowed === true,
      row,
    );
    note('C1-4', '保存后网格仍显示提交前草稿（服务端回填值需刷新后可见）', {
      说明: '已知限制：保存成功后草稿不回填服务端归一化结果，刷新后可见',
    });
    await shot(page, '04-saved-draft-view.png');
  });

  // ------------------------------------------------------------------
  // C1-5 刷新后持久化 + 抽屉产能换算
  // ------------------------------------------------------------------
  await guard('C1-5', '刷新后数据仍在并核对抽屉换算', async () => {
    await page.reload({ waitUntil: 'networkidle' });
    await openProject(page);
    await enterStudio(page);
    await openShiftTiers(page);
    const text = await bodyText(page);
    record('C1-5', '刷新后仍显示已保存行（含 DEFAULT / 2 / 3）', text.includes('DEFAULT'), null);
    await page.locator('[data-cell="0|period_id"]').click();
    await page.waitForTimeout(1200);
    const dtext = await bodyText(page);
    record('C1-5', '抽屉显示基础班次月名义工时 384.0 h', dtext.includes('384.0'), null);
    record('C1-5', '抽屉显示最大班次月名义工时 576.0 h', dtext.includes('576.0'), null);
    record('C1-5', '抽屉显示有效产能工时 361.0 h', dtext.includes('361.0'), null);
    await shot(page, '05-drawer-capacity.png');
    await closeDrawer(page);
  });

  // ------------------------------------------------------------------
  // C1-6 跨字段规则阻断 + 报错定位
  // ------------------------------------------------------------------
  await guard('C1-6', '最大班次小于基础班次应被 422 阻断', async () => {
    await ensureEditMode(page);
    const input = page.locator('[data-cell="0|max_shifts"] input');
    await input.fill('1');
    await page.waitForTimeout(500);
    await page.getByRole('button', { name: '保存入库', exact: true }).click();
    await page.waitForTimeout(3000);
    const pv = await apiGet(`/tables/${TABLE}?limit=50`);
    record('C1-6', '阻断后库内仍为原值（max_shifts=3）', pv.total_rows === 1 && pv.rows[0].max_shifts === 3, pv.rows[0]);
    const expand = page.getByRole('button', { name: '查看', exact: true });
    if (await expand.count()) {
      await expand.first().click();
      await page.waitForTimeout(600);
    }
    const text = await bodyText(page);
    record('C1-6', '面板提示「保存已被服务端阻断，未写库」', text.includes('保存已被服务端阻断'), null);
    record('C1-6', '面板显示跨字段错误文案', text.includes('最大班次数不得小于基础班次数'), null);
    const issue = page.locator('button', { hasText: '最大班次数不得小于基础班次数' }).first();
    if (await issue.count()) {
      await issue.click();
      await page.waitForTimeout(900);
      const focused = await page
        .locator('[data-cell="0|max_shifts"] input')
        .evaluate((el) => el === document.activeElement);
      record('C1-6', '点击报错后聚焦到出错单元格', focused, null);
    } else {
      record('C1-6', '点击报错后聚焦到出错单元格', false, { error: '未找到报错条目按钮' });
    }
    await shot(page, '06-crossfield-blocked.png');
  });

  // ------------------------------------------------------------------
  // C1-7 批内主键冲突整批拒绝
  // ------------------------------------------------------------------
  await guard('C1-7', '批内主键冲突整批拒绝', async () => {
    await page.locator('[data-cell="0|max_shifts"] input').fill('3');
    await page.waitForTimeout(400);
    await page.getByRole('button', { name: '新增行' }).click();
    await page.waitForTimeout(900);
    await pickReference(page, 1, 'line_id', '苏州一号', 'LINE_SZ_1');
    await page.getByRole('button', { name: '保存入库', exact: true }).click();
    await page.waitForTimeout(3000);
    const pv = await apiGet(`/tables/${TABLE}?limit=50`);
    record('C1-7', '整批拒绝且库内仍为 1 行', pv.total_rows === 1, { total_rows: pv.total_rows });
    const text = await bodyText(page);
    record('C1-7', '面板提示主键重复', text.includes('主键') || text.includes('重复'), null);
    await shot(page, '07-duplicate-key-blocked.png');
  });

  await guard('C1-7', '改期间后保存成功（2 行）', async () => {
    await page.locator('[data-cell="1|period_id"] input').fill('2027-02');
    await page.waitForTimeout(500);
    await page.getByRole('button', { name: '保存入库', exact: true }).click();
    await page.waitForTimeout(3000);
    const pv = await apiGet(`/tables/${TABLE}?limit=50`);
    record('C1-7', '保存成功且库内 2 行', pv.total_rows === 2, {
      rows: pv.rows.map((r) => ({ line_id: r.line_id, period_id: r.period_id })),
    });
    await shot(page, '08-two-rows-saved.png');
  });

  // ------------------------------------------------------------------
  // C1-8 产线抽屉跳转
  // ------------------------------------------------------------------
  await guard('C1-8', '产线抽屉改为已入库并可跳转', async () => {
    await closeDrawer(page);
    await page.getByRole('button', { name: '产线资源', exact: true }).click();
    await page.waitForTimeout(2000);
    await page.locator('table tbody tr').first().click();
    await page.waitForTimeout(1200);
    const text = await bodyText(page);
    record('C1-8', '产线抽屉显示「已入库 · 可按期间编辑」', text.includes('已入库 · 可按期间编辑'), null);
    const jump = page.getByRole('button', { name: '打开该产线的班次阶梯' });
    record('C1-8', '存在跳转按钮', (await jump.count()) === 1, null);
    await shot(page, '09-line-drawer-jump.png');
    if (await jump.count()) {
      await jump.first().click();
      await page.waitForTimeout(2200);
      const t2 = await bodyText(page);
      record('C1-8', '跳转后进入班次阶梯并带筛选', t2.includes('筛选仅影响显示'), null);
      await shot(page, '10-after-jump.png');
      const clear = page.locator('label:has(input[placeholder="搜索 / 筛选"]) button').first();
      if (await clear.count()) {
        await clear.click();
        await page.waitForTimeout(600);
      }
    }
    await closeDrawer(page);
  });

  // ------------------------------------------------------------------
  // C1-9 工程视角
  // ------------------------------------------------------------------
  await guard('C1-9', '工程视角显示规范列名', async () => {
    await page.getByRole('button', { name: '工程视角', exact: true }).click();
    await page.waitForTimeout(1500);
    const text = await bodyText(page);
    record('C1-9', '工程视角表头出现规范英文列名', text.includes('calibrated_effective_cap_ratio'), null);
    record('C1-9', '工程视角仍无回写复选框', (await page.locator('label:has-text("同时回写案例")').count()) === 0, null);
    await shot(page, '11-engineering-view.png');
    await page.getByRole('button', { name: '业务视角', exact: true }).click();
    await page.waitForTimeout(800);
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
    pass,
    fail,
    info,
    consoleErrors,
    pageErrors,
    steps,
  };
  fs.writeFileSync(path.join(OUT, 'ui-evidence-p3c.json'), JSON.stringify(summary, null, 2), 'utf-8');
  console.log(`\n=== 汇总：PASS ${pass} / FAIL ${fail} / INFO ${info}；consoleErrors=${consoleErrors.length} pageErrors=${pageErrors.length}`);
  await browser.close();
}
