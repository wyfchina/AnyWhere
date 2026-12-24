// P3.2 Slice A + B 首轮验收证据采集（规格 §7.3 六条门槛）
// 运行环境：隔离工程库 + 隔离案例副本（p32_verify），后端 http://127.0.0.1:8011
// 未验证项一律记 FAIL / SKIP，不记 PASS。
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('evidence_p32');
fs.mkdirSync(OUT, { recursive: true });
const BASE = 'http://127.0.0.1:8011/';
const PROJECT = 'LOK_223';
const SCEN = 'LOK_223_Baseline';
const API = `http://127.0.0.1:8011/api/projects/${PROJECT}/scenarios/${SCEN}`;
const CASE_CSV = path.resolve('..', 'p32_verify', 'cases', 'LOK_223', 'base', 'products.csv');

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

async function enterStudio(page) {
  await page.getByRole('button', { name: /模型数据与校准/ }).first().click();
  await page.waitForSelector('text=业务对象', { timeout: 15000 });
  await page.waitForTimeout(1200);
}

async function openProject(page) {
  await page.goto(BASE, { waitUntil: 'networkidle' });
  const sel = page.locator('select[aria-label="选择工程"]');
  await sel.waitFor({ timeout: 15000 });
  const current = await sel.inputValue();
  if (current !== PROJECT) {
    await sel.selectOption(PROJECT);
    await page.waitForTimeout(1500);
  }
}

function treeItem(page, label) {
  return page.locator(`button[title^="${label}｜"]`).first();
}

async function openTable(page, label) {
  await treeItem(page, label).click();
  await page.waitForTimeout(1500);
}

async function waitEditToolbar(page) {
  await page.getByRole('button', { name: '保存入库', exact: true }).waitFor({ timeout: 15000 });
}

async function findDataCell(page, keys, col) {
  return page.$$eval(
    'table tbody tr',
    (rows, { keys, col }) => {
      for (const tr of rows) {
        let match = true;
        for (const k of keys) {
          const keyCell = tr.querySelector(`[data-cell$="|${k.col}"]`);
          if (!keyCell) {
            match = false;
            break;
          }
          const ctl = keyCell.querySelector('input, select');
          const val = ctl ? ctl.value : (keyCell.textContent || '').trim();
          // 外键列在业务视角展示「业务名 (编码)」，因此按包含匹配
          if (val !== k.value && !val.includes(k.value)) {
            match = false;
            break;
          }
        }
        if (!match) continue;
        const target = tr.querySelector(`[data-cell$="|${col}"]`);
        return target ? target.getAttribute('data-cell') : null;
      }
      return null;
    },
    { keys, col },
  );
}

function cellLocator(page, dataCell) {
  return page.locator(`[data-cell="${dataCell}"]`).first();
}

async function setCell(page, keys, col, value) {
  const dc = await findDataCell(page, keys, col);
  if (!dc) throw new Error(`未找到单元格：${JSON.stringify(keys)}.${col}`);
  const cell = cellLocator(page, dc);
  const select = cell.locator('select');
  if ((await select.count()) > 0) {
    await select.first().selectOption(String(value));
    return dc;
  }
  const input = cell.locator('input').first();
  await input.fill(String(value));
  return dc;
}

async function cellValue(page, keys, col) {
  const dc = await findDataCell(page, keys, col);
  if (!dc) return null;
  const cell = cellLocator(page, dc);
  if ((await cell.locator('select').count()) > 0) return cell.locator('select').first().inputValue();
  if ((await cell.locator('input').count()) > 0) return cell.locator('input').first().inputValue();
  return (await cell.innerText()).trim();
}

async function openDrawerFor(page, keys) {
  const dc = await findDataCell(page, keys, keys[0].col);
  if (!dc) throw new Error(`未找到行：${JSON.stringify(keys)}`);
  await cellLocator(page, dc).click();
  await page.waitForTimeout(600);
}

function drawer(page) {
  return page.locator('aside').filter({ has: page.locator('button[title="关闭抽屉"]') }).first();
}

async function headerInfo(page) {
  return page.$$eval('table thead th', (ths) =>
    ths.map((th) => ({
      text: (th.innerText || '').trim(),
      title: th.getAttribute('title') || '',
      position: getComputedStyle(th).position,
      left: Math.round(th.getBoundingClientRect().left),
      styleLeft: th.style.left || '',
    })),
  );
}

async function apiJson(url, init) {
  const res = await fetch(url, init);
  const text = await res.text();
  let json = null;
  try {
    json = JSON.parse(text);
  } catch {
    json = null;
  }
  return { status: res.status, json, text };
}

const LANE_COLUMNS = [
  'lane_id',
  'origin_site_id',
  'dest_site_id',
  'transport_mode',
  'vehicle_type',
  'rate_type',
  'distance_km',
  'capacity_weight_kg',
  'capacity_volume_m3',
  'capacity_pallets',
  'min_charge_cny',
  'fixed_trip_cost_cny',
  'rate_per_km_cny',
  'rate_per_kg_cny',
  'transit_hours',
  'cutoff_time_hhmm',
];

const browser = await launch();
const context = await browser.newContext({ viewport: { width: 1680, height: 1050 } });
const page = await context.newPage();
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text());
});
page.on('pageerror', (err) => pageErrors.push(String(err)));

// ---------------------------------------------------------------------------
// S0 基线
// ---------------------------------------------------------------------------
await guard('S0', '打开工程并核对一级导航分组', async () => {
  await openProject(page);
  await shot(page, '00-project-loaded.png');
  const text = await bodyText(page);
  const order = ['概览与数据', '模型数据与校准', '规划与仿真实验', '多维结果分析', '联调、孪生与治理'].map((t) => ({
    t,
    idx: text.indexOf(t),
  }));
  const navLabels = [
    '总览与方案对比',
    '模型数据与校准',
    '18月 S&OP 匹配',
    '自主 DES 仿真',
    'GIS 网络与服务区',
    '财务 P&L 与对账',
    '库存、运输与碳排',
    '车间瓶颈与四段归因',
    'Simio L2 联调',
    '运营数字孪生',
    'AI 诊断与门控',
  ];
  const missing = navLabels.filter((l) => !text.includes(l));
  const inGroup1 = order[0].idx >= 0 && order[1].idx > order[0].idx && order[1].idx < order[2].idx;
  record('S0', '11 个一级页面全部保留', missing.length === 0, { missing, order });
  record('S0', '「模型数据与校准」位于第 1 组「概览与数据」', inGroup1, { order });
});

// ---------------------------------------------------------------------------
// ① 导航直觉性
// ---------------------------------------------------------------------------
await guard('①', '1 次点击进入「模型数据与校准」', async () => {
  await enterStudio(page);
  const treeVisible = await page.locator('text=业务对象').first().isVisible();
  const subTabs = await page.evaluate(() => document.body.innerText);
  const tabsOk = ['模型数据维护', '全表健康体检', '大规模聚类降维', '历史基线校准'].every((t) => subTabs.includes(t));
  const noStageCode = !/M3\.[123]/.test(subTabs);
  record('①', '1 次点击从第 1 组进入数据工坊三栏工作台', treeVisible, { clicks: 1 });
  record('①', '顶部 4 子页签已去阶段代号化', tabsOk && noStageCode, { tabsOk, noStageCode });
  await shot(page, '01-studio-entered.png');
});

await guard('①', '制造工程第 4 组自动展开', async () => {
  const bomVisible = await treeItem(page, 'BOM 物料清单').isVisible();
  const lineVisible = await treeItem(page, '产线、加工与换型').isVisible();
  const headerText = await page.locator('aside').filter({ hasText: '业务对象' }).first().innerText();
  record('①', '制造工程下「4. 供应与制造」自动展开', bomVisible && lineVisible, {
    bomVisible,
    lineVisible,
    treeHeader: headerText.split('\n').slice(0, 3).join(' / '),
  });
});

await guard('①', '纯分销工程第 4 组默认折叠（接口桩模拟）', async () => {
  await page.route('**/tables-summary', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    json.topology = { ...json.topology, is_pure_distribution: true };
    await route.fulfill({ response: res, json });
  });
  await openProject(page);
  await enterStudio(page);
  const bomVisible = await treeItem(page, 'BOM 物料清单').isVisible();
  const foldLabel = (await bodyText(page)).includes('纯分销折叠');
  const headerText = await page.locator('aside').filter({ hasText: '业务对象' }).first().innerText();
  record('①', '纯分销工程下「4. 供应与制造」默认折叠并标注（接口桩模拟 topology=true，非真实数据）', !bomVisible && foldLabel, {
    bomVisible,
    foldLabel,
    treeHeader: headerText.split('\n').slice(0, 3).join(' / '),
    simulated: true,
  });
  await shot(page, '01b-pure-distribution-collapsed-simulated.png');
  await page.unroute('**/tables-summary');
  await openProject(page);
  await enterStudio(page);
});

// ---------------------------------------------------------------------------
// ② 双视角一致性
// ---------------------------------------------------------------------------
await guard('②', '业务视角无裸英文表名/列名与阶段代号', async () => {
  await openTable(page, '运输通道与运价');
  await waitEditToolbar(page);
  const headers = await headerInfo(page);
  const rawInHeader = headers.filter((h) => LANE_COLUMNS.some((c) => h.text.includes(c)));
  const tooltipHasRaw = headers.filter((h) => h.title.includes('lane_id')).length;
  const text = await bodyText(page);
  const rawNames = ['transport_lanes', 'supply_edges', 'production_lines', 'inventory_policies', 'demand_orders'];
  const rawHits = rawNames.filter((n) => text.includes(n));
  const rawTableInTree = rawHits.length > 0;
  const stageCode = /M3\.[123]/.test(text);
  const hasChineseHeader = headers.some((h) => h.text.includes('起点站点'));
  record('②', '业务视角表头无规范英文列名（英文名仅在悬浮 tooltip）', rawInHeader.length === 0 && tooltipHasRaw > 0, {
    rawInHeader: rawInHeader.map((h) => h.text),
    tooltipHasRaw,
    sampleHeaders: headers.slice(0, 6).map((h) => h.text.replace(/\n/g, ' | ')),
  });
  record('②', '业务视角对象树/面包屑无裸英文表名且无阶段代号', !rawTableInTree && !stageCode && hasChineseHeader, {
    rawHits,
    stageCode,
    hasChineseHeader,
  });
  await shot(page, '02-business-view.png');
});

await guard('②', '工程视角可查看规范列名与表名', async () => {
  await page.getByRole('button', { name: '工程视角', exact: true }).click();
  await page.waitForTimeout(800);
  const headers = await headerInfo(page);
  const rawShown = headers.filter((h) => h.text.includes('lane_id')).length;
  const text = await bodyText(page);
  const treeShowsTable = text.includes('transport_lanes');
  record('②', '工程视角表头直出规范英文列名、对象树附带底层表名', rawShown > 0 && treeShowsTable, {
    rawShown,
    treeShowsTable,
    sampleHeaders: headers.slice(0, 4).map((h) => h.text.replace(/\n/g, ' | ')),
  });
  await shot(page, '02b-engineering-view.png');
  await page.getByRole('button', { name: '业务视角', exact: true }).click();
  await page.waitForTimeout(600);
});

// ---------------------------------------------------------------------------
// ③ 高频录入与联动
// ---------------------------------------------------------------------------
await guard('③', 'transport_lanes 前 3 列冻结且横向滚动正常', async () => {
  // 精简核心列下表格宽度不足以产生横向滚动，切到「全部字段」验证冻结列
  await page.getByRole('button', { name: '全部字段', exact: true }).click();
  await page.waitForTimeout(800);
  const before = await headerInfo(page);
  const scrollInfo = await page.evaluate(() => {
    const table = document.querySelector('table');
    let el = table.parentElement;
    while (el && !['auto', 'scroll'].includes(getComputedStyle(el).overflowX)) el = el.parentElement;
    if (!el) return null;
    const before = el.scrollLeft;
    el.scrollLeft = 600;
    return { scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, before, after: el.scrollLeft };
  });
  await page.waitForTimeout(500);
  const after = await headerInfo(page);
  const stickyBefore = before.filter((h) => h.position === 'sticky');
  const stickyAfter = after.filter((h) => h.position === 'sticky');
  const frozenStable = stickyBefore.every((h, i) => stickyAfter[i] && Math.abs(h.left - stickyAfter[i].left) <= 1);
  const movedCol = after.find((h) => h.position !== 'sticky' && h.left < 400);
  record('③', '前 3 列（+操作列）冻结，横向滚动后位置不变', stickyBefore.length >= 4 && frozenStable && Boolean(movedCol), {
    stickyCount: stickyBefore.length,
    stickyHeaders: stickyBefore.map((h) => h.text.split('\n')[0]),
    scrollInfo,
    frozenLeftBefore: stickyBefore.map((h) => h.left),
    frozenLeftAfter: stickyAfter.map((h) => h.left),
  });
  await shot(page, '03-frozen-scroll.png');
  await page.evaluate(() => {
    const table = document.querySelector('table');
    let el = table.parentElement;
    while (el && !['auto', 'scroll'].includes(getComputedStyle(el).overflowX)) el = el.parentElement;
    if (el) el.scrollLeft = 0;
  });
  await page.waitForTimeout(400);
  await page.getByRole('button', { name: '精简核心列', exact: true }).click();
  await page.waitForTimeout(600);
});

await guard('③', '外键列可按中文站点名搜索选中', async () => {
  const keys = [{ col: 'lane_id', value: 'LANE_SUP_MAT_A_PLT_EAST' }];
  const before = await cellValue(page, keys, 'origin_site_id');
  const dc = await findDataCell(page, keys, 'origin_site_id');
  const cell = cellLocator(page, dc);
  const input = cell.locator('input').first();
  await input.click();
  await page.waitForTimeout(300);
  await input.fill('备份');
  await page.waitForTimeout(400);
  const optionTexts = await cell.locator('ul li button').allInnerTexts();
  const option = cell.locator('ul li button', { hasText: '备份原料供应商' }).first();
  const optionText = (await option.innerText()).replace(/\n/g, ' ');
  await option.dispatchEvent('mousedown');
  await page.waitForTimeout(400);
  const after = await cellValue(page, keys, 'origin_site_id');
  const dirty = (await bodyText(page)).includes('未保存 1 行');
  record('③', '按中文站点名模糊检索并选中（业务名 · 编码 [角色]）', optionTexts.length >= 1 && after.includes('SUP_MAT_B') && dirty, {
    before,
    optionText,
    optionCount: optionTexts.length,
    after,
    dirty,
  });
  await shot(page, '03b-reference-combobox.png');
  // 两次撤销：一次撤销「选中提交」，一次撤销「检索时输入的查询文本」（外键框允许直接输入编码）
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await page.waitForTimeout(400);
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await page.waitForTimeout(600);
  const restored = await cellValue(page, keys, 'origin_site_id');
  const display = await cellLocator(page, dc).locator('input').first().inputValue();
  const cleanDraft = !(await bodyText(page)).includes('未保存');
  record('③', '撤销恢复原值，且非聚焦态展示「业务名 (编码)」', restored.includes('SUP_MAT_A') && display.includes('主原料供应商') && cleanDraft, {
    restored,
    display,
    cleanDraft,
  });
});

await guard('③', '抽屉随 rate_type 联动并试算单票运费', async () => {
  const keys = [{ col: 'lane_id', value: 'LANE_PLT_EAST_DC_EAST' }];
  await openDrawerFor(page, keys);
  const d = drawer(page);
  const text1 = await d.innerText();
  const ftlHighlight = (text1.match(/强必填/g) || []).length;
  const hasFtlSection = text1.includes('容量上限（FTL 三项强必填）');
  const rateSection1 = (text1.match(/计费方式：[A-Z_]+/) || [''])[0];
  const trial1 = (text1.match(/估算运费：[\d.]+/) || [''])[0];
  record('③', 'FTL 抽屉三项容量强必填高亮 + 单票运费试算', hasFtlSection && ftlHighlight >= 3 && trial1.length > 0, {
    hasFtlSection,
    ftlHighlight,
    rateSection1,
    trial1,
  });
  await shot(page, '03c-drawer-ftl.png');

  // 改 rate_type → 抽屉联动
  await setCell(page, keys, 'rate_type', 'DISTANCE_AND_FIXED');
  await page.waitForTimeout(700);
  const text2 = await drawer(page).innerText();
  const rateSection2 = (text2.match(/计费方式：[A-Z_]+/) || [''])[0];
  const trial2 = (text2.match(/估算运费：[\d.]+/) || [''])[0];
  const hiddenNote = text2.includes('已隐藏与当前计费方式无关的费率字段');
  record('③', 'rate_type 变更后抽屉费率字段与试算实时联动', rateSection2.includes('DISTANCE_AND_FIXED') && hiddenNote, {
    rateSection2,
    trial2,
    hiddenNote,
  });
  await shot(page, '03d-drawer-rate-linkage.png');
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await page.waitForTimeout(500);
});

await guard('③', 'FTL 载重改 0 → 报错面板跳转高亮 + 保存 422 阻断不写库', async () => {
  const keys = [{ col: 'lane_id', value: 'LANE_PLT_EAST_DC_EAST' }];
  await page.getByRole('button', { name: '全部字段', exact: true }).click();
  await page.waitForTimeout(600);
  const before = await cellValue(page, keys, 'capacity_weight_kg');
  await setCell(page, keys, 'capacity_weight_kg', '0');
  await page.waitForTimeout(400);
  await page.getByRole('button', { name: '保存前体检', exact: true }).click();
  await page.waitForTimeout(1500);
  const barText = await bodyText(page);
  const errCount = (barText.match(/错误 \d+/) || [''])[0];
  await page.getByRole('button', { name: '查看', exact: true }).click();
  await page.waitForTimeout(600);
  const panelText = await bodyText(page);
  const blocking = panelText.includes('存在错误：保存已被服务端阻断，未写库');
  // 点击第一条错误 → 定位高亮
  const issueBtn = page.locator('button').filter({ hasText: /第 \d+ 行/ }).first();
  await issueBtn.click();
  await page.waitForTimeout(900);
  const focused = await page.evaluate(() => {
    const el = document.activeElement;
    const cell = el ? el.closest('td') : null;
    return {
      activeTag: el ? el.tagName : null,
      dataCell: cell ? cell.getAttribute('data-cell') : null,
      inViewport: el ? (() => {
        const r = el.getBoundingClientRect();
        return r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth;
      })() : false,
    };
  });
  record('③', '底部报错面板点击后滚至该行并聚焦出错单元格', blocking && focused.dataCell && focused.dataCell.endsWith('|capacity_weight_kg') && focused.inViewport, {
    errCount,
    blocking,
    focused,
  });
  await shot(page, '03e-ftl-error-jump.png');

  // 保存入库 → 422 阻断
  const putPromise = page.waitForResponse((r) => r.url().includes('/tables/transport_lanes') && r.request().method() === 'PUT');
  await page.getByRole('button', { name: '保存入库', exact: true }).click();
  const putRes = await putPromise;
  await page.waitForTimeout(1200);
  const toast = (await bodyText(page)).includes('已阻止写入');
  const api = await apiJson(`${API}/tables/transport_lanes?limit=50`);
  const row = (api.json?.rows || []).find((r) => r.lane_id === 'LANE_PLT_EAST_DC_EAST');
  record('③', '保存被 422 阻断且未写库', putRes.status() === 422 && toast && row && Number(row.capacity_weight_kg) === 12000, {
    putStatus: putRes.status(),
    toast,
    dbCapacityWeightKg: row ? row.capacity_weight_kg : null,
  });
  await shot(page, '03f-save-blocked-422.png');
  await page.getByRole('button', { name: '放弃改动', exact: true }).click();
  await page.waitForTimeout(600);
  await page.getByRole('button', { name: '精简核心列', exact: true }).click();
  await page.waitForTimeout(400);
});

// ---------------------------------------------------------------------------
// ④ 最新设计基线对齐
// ---------------------------------------------------------------------------
await guard('④', '产线抽屉按 5 天工作制展示周名义产能换算', async () => {
  await openTable(page, '产线、加工与换型');
  await page.getByRole('button', { name: '产线资源', exact: true }).click();
  await page.waitForTimeout(1200);
  await waitEditToolbar(page);
  const keys = [{ col: 'line_id', value: 'LINE_PLT_EAST_1' }];
  await openDrawerFor(page, keys);
  const text = await drawer(page).innerText();
  const hasSection = text.includes('周名义产能换算（5 天工作制）');
  const calc = (text.match(/日班工时 [\d.]+ h × [\d.]+ 天 = 周名义 [\d.]+ h/) || [''])[0];
  const weeklyUnits = (text.match(/周名义产量 [\d.]+ 件/) || [''])[0];
  record('④', '产线抽屉按 5 天工作制展示周名义产能换算', hasSection && calc.length > 0, { hasSection, calc, weeklyUnits });
  await shot(page, '04-line-weekly-capacity.png');
});

await guard('④', '第 4 子页签如实标明「规范已登记 · 待入库接入」', async () => {
  await page.getByRole('button', { name: '产线班次阶梯与有效产能', exact: true }).click();
  await page.waitForTimeout(1000);
  const text = await bodyText(page);
  const ok = text.includes('规范已登记 · 待入库接入') && text.includes('只读');
  record('④', '第 4 组第 4 子页签标明「规范已登记 · 待入库接入」且只读', ok, {
    snippet: text.split('\n').filter((l) => l.includes('待入库') || l.includes('只读')).slice(0, 4),
  });
  await shot(page, '04b-shift-tiers-pending.png');
});

await guard('④', '库存/BOM 抽屉展示门禁提示（真实数据）', async () => {
  await openTable(page, '库存补货策略');
  await waitEditToolbar(page);
  const keysRaw = [
    { col: 'facility_id', value: 'PLT_EAST' },
    { col: 'sku_id', value: 'RM_BASE' },
  ];
  await openDrawerFor(page, keysRaw);
  const textRaw = await drawer(page).innerText();
  const hasGate = textRaw.includes('物料门禁前置预检');
  const rawNote = textRaw.includes('外购原料，供应渠道与期初库存齐备');
  await openDrawerFor(page, [
    { col: 'facility_id', value: 'DC_EAST' },
    { col: 'sku_id', value: 'SKU_FG_1' },
  ]);
  const textFg = await drawer(page).innerText();
  const fgNote = textFg.includes('未作为 BOM 组件出现');
  record('④', '库存抽屉展示物料门禁前置预检（真实数据：外购原料齐备 / 成品未触发）', hasGate && rawNote && fgNote, {
    hasGate,
    rawNote,
    fgNote,
  });
  await shot(page, '04c-inventory-gate-real.png');

  await openTable(page, 'BOM 物料清单');
  await waitEditToolbar(page);
  await openDrawerFor(page, [{ col: 'bom_id', value: 'BOM_FG1' }]);
  const textBom = await drawer(page).innerText();
  const bomGate = textBom.includes('多级工艺与门禁提示') && textBom.includes('kpi_publishable=False');
  record('④', 'BOM 抽屉展示多级工艺与无供给原料门禁提示', bomGate, {
    bomGate,
    snippet: textBom.split('\n').filter((l) => l.includes('外购原料') || l.includes('kpi_publishable')).slice(0, 3),
  });
  await shot(page, '04d-bom-gate.png');
});

await guard('④', '自产半成品硬阻断与无供给原料 kpi_publishable 警示（接口桩模拟 + 草稿改动）', async () => {
  // 重载以清空 React Query 跨表缓存，确保桩数据被重新拉取
  await openProject(page);
  await enterStudio(page);
  await page.route('**/tables/manufacturing_edges*', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    json.rows = [
      ...(json.rows || []),
      {
        edge_id: 'SIM_ME_RM_BASE',
        factory_id: 'PLT_EAST',
        line_id: 'LINE_PLT_EAST_1',
        sku_id: 'RM_BASE',
        bom_id: 'BOM_FG1',
        role: 'PRIMARY',
        priority_rank: 1,
        rate_units_per_hour: 30,
        processing_cost_cny_per_unit: 24,
        yield_rate: 1,
      },
    ];
    json.total_rows = json.rows.length;
    await route.fulfill({ response: res, json });
  });
  await page.route('**/tables/supply_edges*', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    json.rows = (json.rows || []).filter((r) => r.raw_sku_id !== 'RM_KEY');
    json.total_rows = json.rows.length;
    await route.fulfill({ response: res, json });
  });

  await openTable(page, '库存补货策略');
  await waitEditToolbar(page);
  const keysBase = [
    { col: 'facility_id', value: 'PLT_EAST' },
    { col: 'sku_id', value: 'RM_BASE' },
  ];
  const keysKey = [
    { col: 'facility_id', value: 'PLT_EAST' },
    { col: 'sku_id', value: 'RM_KEY' },
  ];
  await setCell(page, keysBase, 'initial_on_hand', '0');
  await setCell(page, keysKey, 'initial_on_hand', '0');
  await page.waitForTimeout(500);
  await openDrawerFor(page, keysBase);
  const textBase = await drawer(page).innerText();
  const hardBlock = textBase.includes('自产半成品') && textBase.includes('硬阻断开工');
  await shot(page, '04e-semi-finished-hard-block-simulated.png');
  await openDrawerFor(page, keysKey);
  const textKey = await drawer(page).innerText();
  const noSupply = textKey.includes('无供给信息的外购原料') && textKey.includes('kpi_publishable=False');
  await shot(page, '04f-no-supply-kpi-gate-simulated.png');
  record('④', '多级工艺自产半成品缺料硬阻断提示（接口桩模拟 manufacturing_edges + 草稿期初 0，未保存）', hardBlock, {
    hardBlock,
    simulated: true,
  });
  record('④', '无供给原料触发 kpi_publishable=False 前置警示（接口桩模拟 supply_edges + 草稿期初 0，未保存）', noSupply, {
    noSupply,
    simulated: true,
  });
  await page.getByRole('button', { name: '放弃改动', exact: true }).click();
  await page.waitForTimeout(600);
  await page.unroute('**/tables/manufacturing_edges*');
  await page.unroute('**/tables/supply_edges*');
});

// ---------------------------------------------------------------------------
// ⑤ 跨存储回写恢复
// ---------------------------------------------------------------------------
await guard('⑤', '保存后仅库内修改（待回写 CSV）→ 一键重试回写', async () => {
  await openTable(page, '产品与包装计量');
  await waitEditToolbar(page);
  const keys = [{ col: 'sku_id', value: 'SKU_FG_1' }];
  const original = await cellValue(page, keys, 'unit_value');
  await setCell(page, keys, 'unit_value', '181');
  await page.waitForTimeout(400);
  const csvBefore = fs.readFileSync(CASE_CSV, 'utf8');
  await page.getByRole('button', { name: '保存入库', exact: true }).click();
  await page.waitForTimeout(2000);
  const text = await bodyText(page);
  const locallyEdited = text.includes('仅库内修改（待回写 CSV）');
  const retryBtn = await page.getByRole('button', { name: '重试回写 CSV', exact: true }).isVisible();
  const api = await apiJson(`${API}/tables/products?limit=10`);
  const row = (api.json?.rows || []).find((r) => r.sku_id === 'SKU_FG_1');
  const summary = await apiJson(`${API}/tables-summary`);
  const entry = (summary.json?.tables || []).find((t) => t.table_name === 'products');
  const csvUnchanged = csvBefore.includes('180');
  record('⑤', '未勾选回写时保存入库 → 状态条提示待回写 CSV 且提供一键重试', locallyEdited && retryBtn && Number(row?.unit_value) === 181 && csvUnchanged, {
    locallyEdited,
    retryBtn,
    dbUnitValue: row?.unit_value,
    summaryLocallyEdited: entry?.locally_edited,
    csvStillOriginal: csvUnchanged,
  });
  await shot(page, '05-locally-edited-pending.png');

  // 故障注入：CSV 只读 → csv_sync_pending
  fs.chmodSync(CASE_CSV, 0o444);
  let pendingOk = false;
  let pendingDetail = {};
  try {
    await page.getByRole('button', { name: '重试回写 CSV', exact: true }).click();
    await page.waitForTimeout(2500);
    const text2 = await bodyText(page);
    pendingOk = text2.includes('工程库已保存，CSV 待同步');
    pendingDetail = {
      statusBar: text2.split('\n').filter((l) => l.includes('CSV') || l.includes('同步')).slice(0, 4),
      csvStillOriginal: fs.readFileSync(CASE_CSV, 'utf8').includes('180'),
    };
    await shot(page, '05b-csv-sync-pending-injected.png');
  } finally {
    fs.chmodSync(CASE_CSV, 0o644);
  }
  record('⑤', 'CSV 回写失败时状态条明确提示「工程库已保存，CSV 待同步」（故障注入：隔离副本 CSV 只读）', pendingOk, {
    ...pendingDetail,
    injected: true,
  });

  // 恢复权限后重试成功
  await page.getByRole('button', { name: '重试回写 CSV', exact: true }).click();
  await page.waitForTimeout(2500);
  const text3 = await bodyText(page);
  const synced = text3.includes('已同步') && !text3.includes('仅库内修改');
  const csvAfter = fs.readFileSync(CASE_CSV, 'utf8');
  const summary2 = await apiJson(`${API}/tables-summary`);
  const entry2 = (summary2.json?.tables || []).find((t) => t.table_name === 'products');
  record('⑤', '一键重试回写成功后恢复一致（状态条已同步、CSV 已更新、待回写标记消失）', synced && csvAfter.includes('181') && entry2?.locally_edited === false, {
    synced,
    csvHasNewValue: csvAfter.includes('181'),
    summaryLocallyEdited: entry2?.locally_edited,
  });
  await shot(page, '05c-csv-resynced.png');

  // 还原数据
  await setCell(page, keys, 'unit_value', String(original));
  await page.waitForTimeout(300);
  const cb = page.locator('label', { hasText: '同时回写案例' }).locator('input[type="checkbox"]').first();
  await cb.check();
  await page.getByRole('button', { name: '保存入库', exact: true }).click();
  await page.waitForTimeout(2000);
  const csvRestored = fs.readFileSync(CASE_CSV, 'utf8');
  const summary3 = await apiJson(`${API}/tables-summary`);
  const entry3 = (summary3.json?.tables || []).find((t) => t.table_name === 'products');
  note('⑤', '证据采集后已还原 products.unit_value 并回写 CSV', {
    csvRestored: csvRestored.includes('180'),
    locallyEdited: entry3?.locally_edited,
  });
  await cb.uncheck();
});

// ---------------------------------------------------------------------------
// ⑥ 兼容性不退化
// ---------------------------------------------------------------------------
await guard('⑥', '既有 16 张表读写与保存前体检（API 级）', async () => {
  const tables = [
    'sites',
    'products',
    'bom',
    'supplier_catalog',
    'production_lines',
    'changeover_matrix',
    'transport_lanes',
    'fleets',
    'inventory_policies',
    'sourcing_rules',
    'demand_orders',
    'facility_expenses',
    'events',
    'supply_edges',
    'manufacturing_edges',
    'distribution_edges',
  ];
  const results = [];
  for (const t of tables) {
    const prev = await apiJson(`${API}/tables/${t}?offset=0&limit=5000`);
    const rows = prev.json?.rows ?? [];
    if (rows.length === 0) {
      results.push({
        table: t,
        getStatus: prev.status,
        rows: 0,
        putStatus: null,
        valid: null,
        errors: 0,
        skipped: '空表跳过 PUT',
      });
      continue;
    }
    const put = await apiJson(`${API}/tables/${t}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rows, dry_run: true, write_back_csv: false }),
    });
    results.push({
      table: t,
      getStatus: prev.status,
      rows: prev.json?.total_rows ?? null,
      putStatus: put.status,
      valid: put.json?.valid ?? null,
      errors: (put.json?.errors || []).length,
    });
  }
  const bad = results.filter(
    (r) => r.getStatus !== 200 || (r.putStatus !== null && (r.putStatus !== 200 || r.valid !== true)),
  );
  record('⑥', '16 张表 GET 预览 + PUT dry_run 体检全部通过', bad.length === 0, { bad, sample: results.slice(0, 4) });
});

await guard('⑥', 'Excel 粘贴导入（草稿态，不保存）', async () => {
  await openTable(page, '车队与运力池');
  await waitEditToolbar(page);
  await page.getByRole('button', { name: 'Excel 粘贴导入', exact: true }).click();
  await page.waitForTimeout(500);
  const tsv = ['facility_id\tvehicle_type\tquantity\tfixed_cost_cny\tcost_time_unit', 'DC_EAST\tVAN_CITY\t5\t360\tday'].join('\n');
  await page.locator('textarea').first().fill(tsv);
  await page.getByRole('button', { name: '解析并写入草稿', exact: true }).click();
  await page.waitForTimeout(1000);
  const text = await bodyText(page);
  const draft3 = text.includes('草稿 3 行');
  const toast = text.includes('已导入 1 行');
  record('⑥', 'Excel 粘贴导入写入草稿（追加 1 行）', draft3 && toast, { draft3, toast });
  await shot(page, '06-paste-import.png');
  await page.getByRole('button', { name: '放弃改动', exact: true }).click();
  await page.waitForTimeout(600);
  const text2 = await bodyText(page);
  record('⑥', '放弃改动后草稿恢复为 2 行（未写库）', text2.includes('草稿 2 行') || text2.includes('共 2 行'), {
    snippet: text2.split('\n').filter((l) => l.includes('行')).slice(0, 4),
  });
});

await guard('⑥', '多表 Excel 导出可用', async () => {
  const url = `${API}/export-master-excel`;
  const res = await fetch(url);
  const buf = Buffer.from(await res.arrayBuffer());
  const isZip = buf.length > 4 && buf[0] === 0x50 && buf[1] === 0x4b;
  const contentType = res.headers.get('content-type');
  record('⑥', '导出多表 Excel 接口返回有效 xlsx', res.status === 200 && isZip && buf.length > 10000, {
    status: res.status,
    contentType,
    bytes: buf.length,
    isZip,
  });
  const btn = page.getByRole('button', { name: '导出多表 Excel', exact: true });
  const btnVisible = await btn.isVisible();
  await btn.click();
  await page.waitForTimeout(800);
  const toast = (await bodyText(page)).includes('正在导出当前情景的多表 Excel 主数据');
  record('⑥', '「导出多表 Excel」按钮可点击并给出提示', btnVisible && toast, { btnVisible, toast });
});

// ---------------------------------------------------------------------------
// 汇总
// ---------------------------------------------------------------------------
const report = {
  generatedAt: new Date().toISOString(),
  base: BASE,
  project: PROJECT,
  scenario: SCEN,
  viewport: '1680x1050',
  browser: 'msedge headless (playwright-core)',
  steps,
  consoleErrors,
  pageErrors,
};
fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(report, null, 2), 'utf8');
const pass = steps.filter((s) => s.ok === true).length;
const fail = steps.filter((s) => s.ok === false).length;
const info = steps.filter((s) => s.ok === null).length;
console.log(`\nSUMMARY pass=${pass} fail=${fail} info=${info} consoleErrors=${consoleErrors.length} pageErrors=${pageErrors.length}`);
await browser.close();
