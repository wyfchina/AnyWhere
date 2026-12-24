// NO-First Phase 1 验收证据采集：前端 6 页导航 + P3.3 运行前输入硬门禁（硬阻断 / 确认 / 改数据重阻断 / 错误定位）
// 运行环境：隔离工程库 + 隔离案例副本（p1_verify），后端 http://127.0.0.1:8021 同时托管 dist 静态资源
// 依赖：playwright-core（在含 node_modules 的目录内运行）；P1_DB / P1_PY 由环境变量指定
// 原则：未验证项一律记 FAIL / INFO，不记 PASS。
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const OUT = path.resolve(process.env.P1_OUT ?? 'evidence_p1');
fs.mkdirSync(OUT, { recursive: true });
const PORT = Number(process.env.P1_PORT ?? 8021);
const BASE = `http://127.0.0.1:${PORT}/`;
const PROJECT = 'sandbox_24w';
const SCEN = 'Anylo_Sandbox_24W_SIM';
const API = `http://127.0.0.1:${PORT}/api/projects/${PROJECT}/scenarios/${SCEN}`;
const DB = process.env.P1_DB;
const PY = process.env.P1_PY ?? 'python';
if (!DB) {
  console.error('缺少环境变量 P1_DB（隔离工程库绝对路径）');
  process.exit(2);
}

const steps = [];
const consoleErrors = [];
const pageErrors = [];

function record(gate, name, ok, detail) {
  steps.push({ gate, name, ok: Boolean(ok), detail: detail ?? null });
  console.log(`${ok ? 'PASS' : 'FAIL'} | [${gate}] ${name} | ${detail ? JSON.stringify(detail).slice(0, 500) : ''}`);
}
function note(gate, name, detail) {
  steps.push({ gate, name, ok: null, detail: detail ?? null });
  console.log(`INFO | [${gate}] ${name} | ${detail ? JSON.stringify(detail).slice(0, 500) : ''}`);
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

async function apiPostRaw(url, body) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  const text = await res.text();
  let json = null;
  try {
    json = JSON.parse(text);
  } catch {
    json = null;
  }
  return { status: res.status, json, text: text.slice(0, 400) };
}

function dbExec(sql) {
  const code =
    'import sqlite3,sys; con=sqlite3.connect(sys.argv[1]); con.execute(sys.argv[2]); con.commit(); con.close()';
  execFileSync(PY, ['-c', code, DB, sql], { encoding: 'utf8' });
}
function dbQuery(sql) {
  const code = 'import sqlite3,sys,json; con=sqlite3.connect(sys.argv[1]); print(json.dumps(con.execute(sys.argv[2]).fetchone()))';
  const out = execFileSync(PY, ['-c', code, DB, sql], { encoding: 'utf8' });
  return JSON.parse(out.trim());
}

const browser = await launch();
const context = await browser.newContext({ viewport: { width: 1680, height: 1050 } });
const page = await context.newPage();
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text());
});
page.on('pageerror', (err) => pageErrors.push(String(err)));

async function navTo(label, waitText) {
  await page.locator(`aside nav button[title="${label}"]`).click();
  if (waitText) await page.waitForSelector(`text=${waitText}`, { timeout: 30000 });
  await page.waitForTimeout(1500);
}

// 页面刷新后应用会回到默认（首个）工程，这里重新选中隔离工程与目标情景
async function selectProject() {
  const sel = page.locator('select[aria-label="选择工程"]');
  await sel.waitFor({ timeout: 30000 });
  if ((await sel.inputValue()) !== PROJECT) {
    await sel.selectOption(PROJECT);
    await page.waitForTimeout(2500);
  }
  return (await sel.inputValue()) === PROJECT;
}

async function selectDesScenario() {
  const sel = page.locator('select[aria-label="选择目标场景"]');
  if (!(await sel.count())) return false;
  if ((await sel.first().inputValue()) !== SCEN) {
    await sel.first().selectOption(SCEN);
    await page.waitForTimeout(1500);
  }
  return (await sel.first().inputValue()) === SCEN;
}

async function openSitesTable() {
  await page.locator('button[title^="站点与设施｜"]').first().click();
  await page.waitForTimeout(2500);
}

async function ensureEditMode() {
  if (await page.getByRole('button', { name: '新增行' }).count()) return;
  const enter = page.getByRole('button', { name: '开启在线编辑' });
  if (await enter.count()) {
    await enter.click();
    await page.waitForTimeout(2500);
  }
}

async function setWriteBack(want) {
  const cb = page.locator('label:has-text("同时回写案例") input[type="checkbox"]').first();
  if (!(await cb.count())) return false;
  if (want) await cb.check();
  else await cb.uncheck();
  await page.waitForTimeout(300);
  return true;
}

async function cellValue(row, col) {
  const cell = page.locator(`[data-cell="${row}|${col}"]`).first();
  const input = cell.locator('input');
  if (await input.count()) return (await input.first().inputValue()).trim();
  return (await cell.innerText()).trim();
}

async function fillCell(row, col, value) {
  const input = page.locator(`[data-cell="${row}|${col}"] input`).first();
  await input.click();
  await input.fill(value);
  await page.waitForTimeout(400);
}

async function clickSave() {
  await page.getByRole('button', { name: '保存入库', exact: true }).click();
  await page.waitForTimeout(4000);
}

async function btnState(name, exact = true) {
  const b = page.getByRole('button', { name, exact });
  const count = await b.count();
  return { count, disabled: count ? await b.first().isDisabled() : null };
}

const NAV_EXPECTED = [
  '决策总览与方案对比',
  '模型数据与体检',
  '路网与绿地选址（GFA）',
  '网络优化与 S&OP（NO）',
  '风险仿真压测（DES）',
  '批跑自动化与治理',
];

try {
  // ------------------------------------------------------------------
  // P1-1 一级导航 11 页收口为 6 页
  // ------------------------------------------------------------------
  await guard('P1-1', '打开应用并选择工程', async () => {
    await page.goto(BASE, { waitUntil: 'networkidle' });
    const sel = page.locator('select[aria-label="选择工程"]');
    await sel.waitFor({ timeout: 30000 });
    await sel.selectOption(PROJECT);
    await page.waitForTimeout(2500);
    record('P1-1', '工程选择成功', (await sel.inputValue()) === PROJECT, null);
  });

  await guard('P1-1', '导航项与分组', async () => {
    const titles = await page
      .locator('aside nav button[title]')
      .evaluateAll((els) => els.map((e) => e.getAttribute('title')));
    record('P1-1', '一级导航恰为 6 项且顺序正确', JSON.stringify(titles) === JSON.stringify(NAV_EXPECTED), { titles });
    const navText = await page.locator('aside nav').innerText();
    record(
      'P1-1',
      '分组为「决策与数据」「规划、压测与治理」',
      navText.includes('决策与数据') && navText.includes('规划、压测与治理'),
      null,
    );
    record(
      'P1-1',
      '导航无 Simio / 数字孪生 / 车间瓶颈 入口',
      !navText.toLowerCase().includes('simio') && !navText.includes('数字孪生') && !navText.includes('车间瓶颈'),
      { navText: navText.replace(/\s+/g, ' ').slice(0, 200) },
    );
    await shot(page, '01-nav-6pages.png');
  });

  const pageChecks = [
    ['决策总览与方案对比', 'Base + Overlay 场景谱系', '02-overview.png'],
    ['模型数据与体检', '业务对象', '03-studio.png'],
    ['路网与绿地选址（GFA）', '自主 GFA 选址', '04-network.png'],
    ['网络优化与 S&OP（NO）', '18 个月月度 S&OP 资源匹配与双模决策台', '05-sop.png'],
    ['风险仿真压测（DES）', '自主表驱动供应链离散事件仿真（DES）与安全库存寻参', '06-des.png'],
    ['批跑自动化与治理', '分权式 AI 异常诊断、规则合规与前提证伪', '07-governance.png'],
  ];
  for (const [label, marker, file] of pageChecks) {
    await guard('P1-1', `进入「${label}」`, async () => {
      await navTo(label, marker);
      const text = await bodyText(page);
      record('P1-1', `「${label}」页面渲染（命中标识「${marker}」）`, text.includes(marker), null);
      await shot(page, file);
    });
  }

  // ------------------------------------------------------------------
  // P1-2 数据工坊未确认态
  // ------------------------------------------------------------------
  await guard('P1-2', '数据工坊未确认态', async () => {
    await navTo('模型数据与体检', '业务对象');
    await openSitesTable();
    const text = await bodyText(page);
    record('P1-2', '状态条显示「尚未确认输入版本」', text.includes('尚未确认输入版本'), null);
    const st = await btnState('确认输入版本');
    record('P1-2', '存在可点击的「确认输入版本」按钮', st.count === 1 && st.disabled === false, st);
    const g = await apiGet('/run-gate');
    record('P1-2', 'run-gate 接口返回 NOT_CONFIRMED / 409', g.reason_code === 'NOT_CONFIRMED' && g.status_code === 409, {
      reason: g.reason_code,
      status: g.status_code,
      errors: g.error_count,
      warnings: g.warning_count,
    });
    await shot(page, '08-studio-not-confirmed.png');
  });

  // ------------------------------------------------------------------
  // P1-3 NO/S&OP 页硬阻断
  // ------------------------------------------------------------------
  await guard('P1-3', 'NO 页门禁硬阻断', async () => {
    const planPromise = page
      .waitForResponse((r) => r.url().includes('/api/sop/plan'), { timeout: 6000 })
      .then((r) => ({ status: r.status() }))
      .catch(() => null);
    await navTo('网络优化与 S&OP（NO）', '18 个月月度 S&OP 资源匹配与双模决策台');
    await page.waitForTimeout(2500);
    const text = await bodyText(page);
    record('P1-3', '门禁条显示「输入版本尚未确认，运行已被阻断」', text.includes('输入版本尚未确认，运行已被阻断'), null);
    const gated = ['秒算 4 策略对比', '代表周物理标定', '载入 ALX NO 实跑对账', '导出 ERP 复核包', 'Plan vs Actual 复盘', 'IIS 硬冲突溯源'];
    const states = {};
    for (const name of gated) states[name] = await btnState(name);
    record(
      'P1-3',
      '6 个求解 / 标定 / 对账 / 复盘入口全部禁用',
      Object.values(states).every((s) => s.count === 1 && s.disabled === true),
      states,
    );
    const plan = await planPromise;
    record('P1-3', '未确认态下页面未自动触发 /api/sop/plan', plan === null, { plan });
    const exp = await btnState('导出 ALX NO (60表)');
    record('P1-3', '纯导出入口不挂门禁（保持可用）', exp.count === 1 && exp.disabled === false, exp);
    record('P1-3', '界面无「强制运行 / 跳过门禁 / skip_gate」入口', !/强制运行|跳过门禁|skip_gate/.test(text), null);
    await shot(page, '09-sop-blocked.png');
  });

  // ------------------------------------------------------------------
  // P1-4 DES 页硬阻断 + 服务端零绕过
  // ------------------------------------------------------------------
  await guard('P1-4', 'DES 页门禁硬阻断', async () => {
    await navTo('风险仿真压测（DES）', '自主表驱动供应链离散事件仿真（DES）与安全库存寻参');
    await page.waitForTimeout(2500);
    const text = await bodyText(page);
    record('P1-4', '门禁条显示「输入版本尚未确认，运行已被阻断」', text.includes('输入版本尚未确认，运行已被阻断'), null);
    const runBtn = await btnState('运行自主 DES 仿真');
    record('P1-4', '「运行自主 DES 仿真」按钮禁用', runBtn.count === 1 && runBtn.disabled === true, runBtn);

    const tabStates = {};
    for (const [tab, btn] of [
      ['参数变化实验', '启动参数变化实验'],
      ['多场景对比实验', /一键对比所选/],
      ['风险分析实验', '启动随机风险分析实验'],
      ['安全库存自动寻优', '启动安全库存自动寻优'],
    ]) {
      await page.getByRole('button', { name: tab, exact: true }).click();
      await page.waitForTimeout(1200);
      const b = page.getByRole('button', { name: btn });
      const count = await b.count();
      tabStates[tab] = { count, disabled: count ? await b.first().isDisabled() : null };
    }
    record(
      'P1-4',
      '变化 / 对比 / 风险 / 寻优 四个子页签的运行按钮全部禁用',
      Object.values(tabStates).every((s) => s.count === 1 && s.disabled === true),
      tabStates,
    );
    await page.getByRole('button', { name: '仿真实验', exact: true }).click();
    await page.waitForTimeout(800);

    const bypass = await apiPostRaw(`${BASE}api/des/run?skip_gate=true&force=true`, {
      project_id: PROJECT,
      scenario_id: SCEN,
      skip_gate: true,
      force: true,
    });
    record(
      'P1-4',
      '服务端 /api/des/run 在 skip_gate=true&force=true 下仍返回 409 NOT_CONFIRMED',
      bypass.status === 409 && bypass.json?.detail?.reason_code === 'NOT_CONFIRMED',
      { status: bypass.status, reason: bypass.json?.detail?.reason_code, issues: bypass.json?.detail?.report?.issues?.length },
    );
    await shot(page, '10-des-blocked.png');
  });

  // ------------------------------------------------------------------
  // P1-5 一键跳回工坊并确认输入版本
  // ------------------------------------------------------------------
  await guard('P1-5', '跳回工坊并确认输入版本', async () => {
    await page.getByRole('button', { name: '前往数据工坊确认输入版本' }).click();
    await page.waitForSelector('text=业务对象', { timeout: 30000 });
    await page.waitForTimeout(2500);
    const text = await bodyText(page);
    record('P1-5', '点击门禁条按钮后落到数据工坊', text.includes('业务对象'), null);
    const btn = page.getByRole('button', { name: '确认输入版本', exact: true });
    await btn.click();
    await page.waitForSelector('text=输入版本已确认', { timeout: 30000 });
    await page.waitForTimeout(1200);
    const g = await apiGet('/run-gate');
    record('P1-5', '确认后 run-gate 为 OK / 200', g.passed === true && g.reason_code === 'OK', {
      reason: g.reason_code,
      status: g.status_code,
      confirmed_at: g.confirmed_at,
    });
    await shot(page, '11-studio-confirmed.png');
  });

  // ------------------------------------------------------------------
  // P1-6 确认后放行（NO 自动求解 + DES 真实运行）
  // ------------------------------------------------------------------
  await guard('P1-6', '确认后 NO 页放行并自动求解', async () => {
    const planPromise = page
      .waitForResponse((r) => r.url().includes('/api/sop/plan'), { timeout: 300000 })
      .then((r) => ({ status: r.status(), url: r.url().replace(BASE, '') }))
      .catch((e) => ({ status: null, error: String(e && e.message ? e.message : e) }));
    await navTo('网络优化与 S&OP（NO）', '18 个月月度 S&OP 资源匹配与双模决策台');
    await page.waitForSelector('text=输入版本已确认，可启动运行', { timeout: 30000 });
    const text = await bodyText(page);
    record('P1-6', '门禁条显示「输入版本已确认，可启动运行」', text.includes('输入版本已确认，可启动运行'), null);
    const plan = await planPromise;
    record('P1-6', '门禁通过后自动求解 /api/sop/plan 返回 200', plan.status === 200, plan);
    // 求解进行中「秒算 4 策略对比」文案会切换为「求解对比中…」，待求解结束后再核对入口可用性
    await page.waitForSelector('text=秒算 4 策略对比', { timeout: 180000 }).catch(() => null);
    await page.waitForTimeout(1500);
    const states = {};
    for (const name of ['秒算 4 策略对比', '代表周物理标定', '导出 ERP 复核包', 'Plan vs Actual 复盘', 'IIS 硬冲突溯源']) {
      states[name] = await btnState(name);
    }
    record(
      'P1-6',
      '求解 / 标定 / 复核 / 复盘 / IIS 入口恢复可用',
      Object.values(states).every((s) => s.count === 1 && s.disabled === false),
      states,
    );
    await shot(page, '12-sop-passed.png');
  });

  await guard('P1-6', '确认后 DES 真实运行', async () => {
    await navTo('风险仿真压测（DES）', '自主表驱动供应链离散事件仿真（DES）与安全库存寻参');
    await page.waitForSelector('text=输入版本已确认，可启动运行', { timeout: 30000 });
    const runBtn = page.getByRole('button', { name: '运行自主 DES 仿真' });
    record('P1-6', '「运行自主 DES 仿真」按钮恢复可用', (await runBtn.count()) === 1 && !(await runBtn.isDisabled()), null);
    const desPromise = page
      .waitForResponse((r) => r.url().includes('/api/des/run'), { timeout: 600000 })
      .then((r) => ({ status: r.status(), url: r.url().replace(BASE, '') }))
      .catch((e) => ({ status: null, error: String(e && e.message ? e.message : e) }));
    await runBtn.click();
    const des = await desPromise;
    record('P1-6', '点击运行后 /api/des/run 返回 200', des.status === 200, des);
    await page.waitForTimeout(3000);
    await shot(page, '13-des-passed.png');
  });

  // ------------------------------------------------------------------
  // P1-7 改数据后重新阻断（DATA_CHANGED）
  // ------------------------------------------------------------------
  await guard('P1-7', '改数据后重新阻断', async () => {
    await navTo('模型数据与体检', '业务对象');
    await openSitesTable();
    await ensureEditMode();
    await setWriteBack(false);
    const orig = await cellValue(0, 'site_name');
    await fillCell(0, 'site_name', `${orig}_P1`);
    await clickSave();
    // 状态条需等 run-gate 查询重算完成后再更新，这里等待文案出现而不是固定延时
    const barOk = await page
      .waitForSelector('text=数据已修改，需重新确认', { timeout: 60000 })
      .then(() => true)
      .catch(() => false);
    const text = await bodyText(page);
    record('P1-7', '保存后状态条显示「数据已修改，需重新确认」', barOk && text.includes('数据已修改，需重新确认'), {
      orig,
      now: await cellValue(0, 'site_name'),
    });
    const g = await apiGet('/run-gate');
    record('P1-7', 'run-gate 为 DATA_CHANGED / 409', g.reason_code === 'DATA_CHANGED' && g.status_code === 409, {
      reason: g.reason_code,
      status: g.status_code,
    });
    const re = await btnState('重新确认输入版本');
    record('P1-7', '按钮切换为「重新确认输入版本」且可点击', re.count === 1 && re.disabled === false, re);
    await shot(page, '14-studio-data-changed.png');

    await navTo('风险仿真压测（DES）', '自主表驱动供应链离散事件仿真（DES）与安全库存寻参');
    await page.waitForTimeout(2500);
    const text2 = await bodyText(page);
    record(
      'P1-7',
      'DES 门禁条显示「输入数据在确认之后已被修改，运行已被阻断」',
      text2.includes('输入数据在确认之后已被修改，运行已被阻断'),
      null,
    );
    const runBtn = await btnState('运行自主 DES 仿真');
    record('P1-7', '改数据后「运行自主 DES 仿真」再次禁用', runBtn.count === 1 && runBtn.disabled === true, runBtn);
    await shot(page, '15-des-data-changed.png');

    await page.getByRole('button', { name: '前往数据工坊确认输入版本' }).click();
    await page.waitForSelector('text=业务对象', { timeout: 30000 });
    await page.waitForTimeout(2500);
    await page.getByRole('button', { name: '重新确认输入版本', exact: true }).click();
    await page.waitForSelector('text=输入版本已确认', { timeout: 30000 });
    await page.waitForTimeout(1200);
    const g2 = await apiGet('/run-gate');
    record('P1-7', '重新确认后 run-gate 回到 OK / 200', g2.passed === true && g2.reason_code === 'OK', {
      reason: g2.reason_code,
      status: g2.status_code,
    });
  });

  // ------------------------------------------------------------------
  // P1-8 校验错误硬阻断 + 一键定位出错单元格
  // ------------------------------------------------------------------
  await guard('P1-8', '校验错误硬阻断与单元格定位', async () => {
    const pk = dbQuery(
      `SELECT id FROM scenarios WHERE project_id='${PROJECT}' AND scenario_id='${SCEN}'`,
    )[0];
    const row = dbQuery(`SELECT id, latitude FROM sites WHERE scenario_pk=${pk} ORDER BY id LIMIT 1`);
    const rowId = row[0];
    const origLat = row[1];
    dbExec(`UPDATE sites SET latitude=95 WHERE id=${rowId}`);
    try {
      await page.reload({ waitUntil: 'networkidle' });
      const projOk = await selectProject();
      await navTo('风险仿真压测（DES）', '自主表驱动供应链离散事件仿真（DES）与安全库存寻参');
      const scenOk = await selectDesScenario();
      record('P1-8', '刷新后重新选中隔离工程与目标情景（取证环境复位）', projOk && scenOk, { projOk, scenOk });
      // 刷新后门禁查询要重算哈希与全量校验，耗时不定，这里等待阻断文案出现
      const barOk = await page
        .waitForSelector('text=输入数据存在校验错误，运行已被阻断', { timeout: 120000 })
        .then(() => true)
        .catch(() => false);
      const text = await bodyText(page);
      record(
        'P1-8',
        '门禁条显示「输入数据存在校验错误，运行已被阻断」',
        barOk && text.includes('输入数据存在校验错误，运行已被阻断'),
        null,
      );
      const jump = page.getByRole('button', { name: /跳回数据工坊定位出错单元格/ });
      record('P1-8', '存在「跳回数据工坊定位出错单元格」按钮', (await jump.count()) === 1, {
        label: (await jump.count()) ? (await jump.first().innerText()).trim() : null,
      });
      const runBtn = await btnState('运行自主 DES 仿真');
      record('P1-8', '存在错误时「运行自主 DES 仿真」禁用', runBtn.count === 1 && runBtn.disabled === true, runBtn);

      const blocked = await apiPostRaw(`${BASE}api/des/run`, { project_id: PROJECT, scenario_id: SCEN });
      const issues = blocked.json?.detail?.report?.issues ?? [];
      const first = issues[0] ?? null;
      record(
        'P1-8',
        '服务端 /api/des/run 返回 422 且带单元格级报告（sites / latitude / E_RANGE）',
        blocked.status === 422 &&
          blocked.json?.detail?.reason_code === 'VALIDATION_ERROR' &&
          first?.table === 'sites' &&
          first?.field === 'latitude' &&
          first?.code === 'E_RANGE',
        { status: blocked.status, reason: blocked.json?.detail?.reason_code, first },
      );
      await shot(page, '16-des-validation-error.png');

      await jump.first().click();
      await page.waitForSelector('text=业务对象', { timeout: 30000 });
      await page.waitForSelector('[data-cell$="|latitude"]', { timeout: 60000 }).catch(() => null);
      await page.waitForTimeout(4000);
      const text2 = await bodyText(page);
      record(
        'P1-8',
        '跳转后工坊出现错误提示（含 E_RANGE / 纬度 / latitude）',
        text2.includes('E_RANGE') || text2.includes('纬度') || text2.includes('latitude'),
        null,
      );
      const cellInfo = await page.evaluate(() => {
        const td = document.querySelector('[data-cell="0|latitude"]');
        const input = td ? td.querySelector('input,select') : null;
        return {
          exists: Boolean(td),
          title: td ? td.getAttribute('title') : null,
          inputTitle: input ? input.getAttribute('title') : null,
          inputClass: input ? input.className : null,
          message: td ? td.innerText.trim().slice(0, 120) : null,
        };
      });
      const hasCode = `${cellInfo.title ?? ''}${cellInfo.inputTitle ?? ''}`.includes('E_RANGE');
      const hasErrorStyle = (cellInfo.inputClass ?? '').includes('border-[var(--danger)]');
      record('P1-8', '出错单元格显示 E_RANGE 提示与错误样式（单元格级）', cellInfo.exists && hasCode && hasErrorStyle, cellInfo);
      const focus = await page.evaluate(() => {
        const el = document.activeElement;
        const cell = el && el.closest ? el.closest('[data-cell]') : null;
        return { tag: el ? el.tagName : null, cell: cell ? cell.getAttribute('data-cell') : null };
      });
      record('P1-8', '焦点落在出错单元格（列 latitude）', focus.cell !== null && focus.cell.endsWith('|latitude'), focus);
      const confirmBtn = await btnState('确认输入版本');
      record('P1-8', '存在错误时「确认输入版本」按钮禁用', confirmBtn.count === 1 && confirmBtn.disabled === true, confirmBtn);
      await shot(page, '17-studio-error-cell.png');
    } finally {
      dbExec(`UPDATE sites SET latitude=${origLat} WHERE id=${rowId}`);
    }

    await page.reload({ waitUntil: 'networkidle' });
    await selectProject();
    await navTo('模型数据与体检', '业务对象');
    await openSitesTable();
    await page.waitForTimeout(2000);
    const g = await apiGet('/run-gate');
    // 哈希按内容计算：把出错数据恢复成已确认时的内容后，门禁应直接回到 OK（无需重新确认）
    record('P1-8', '恢复出错数据后 run-gate 回到 OK / 200（哈希按内容计算）', g.passed === true && g.reason_code === 'OK', {
      reason: g.reason_code,
      status: g.status_code,
      errors: g.error_count,
    });
    const btn = page.getByRole('button', { name: /确认输入版本/ });
    if (g.reason_code !== 'OK' && (await btn.count())) {
      await btn.first().click();
      await page.waitForSelector('text=输入版本已确认', { timeout: 30000 });
      const g2 = await apiGet('/run-gate');
      record('P1-8', '重新确认后 run-gate 回到 OK / 200', g2.passed === true && g2.reason_code === 'OK', {
        reason: g2.reason_code,
        status: g2.status_code,
      });
    } else if (g.reason_code !== 'OK') {
      record('P1-8', '恢复后出现确认按钮', false, null);
    }
    await shot(page, '18-studio-restored-confirmed.png');
  });
} finally {
  const pass = steps.filter((s) => s.ok === true).length;
  const fail = steps.filter((s) => s.ok === false).length;
  const info = steps.filter((s) => s.ok === null).length;
  console.log(`\n=== 汇总：PASS ${pass} / FAIL ${fail} / INFO ${info}；consoleErrors=${consoleErrors.length} pageErrors=${pageErrors.length}`);
  if (consoleErrors.length) console.log('consoleErrors:', JSON.stringify(consoleErrors.slice(0, 10)));
  if (pageErrors.length) console.log('pageErrors:', JSON.stringify(pageErrors.slice(0, 10)));
  fs.writeFileSync(
    path.join(OUT, 'p1_gate_summary.json'),
    JSON.stringify({ pass, fail, info, consoleErrors, pageErrors, steps }, null, 2),
    'utf8',
  );
  await browser.close();
}
