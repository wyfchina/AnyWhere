"""审计修复 v1 隔离前端真实浏览器复验（headless Edge + CDP，1440x900）。

用途：仅取证。驱动**已启动**的隔离服务（默认 http://127.0.0.1:8137，其工程库、
cases 副本、runs、exports 全部落在临时目录），按真实点击路径复现 bm_t1 场景，
落盘截图、console 错误与可见文案技术词扫描结果。

约束：
- 不触碰 output/project.sqlite，也不写入仓库内任何业务库；所有写入都由隔离服务完成。
- 只做「点按钮 / 填输入框 / 读页面文本 / 截图」，不调用页面内部框架对象。
- 截图统一 1440x900（--window-size + Emulation.setDeviceMetricsOverride 双保险）。

用法：
    python e2e_headless_capture.py --out <证据目录> [--base http://127.0.0.1:8137]
                                   [--port 9333] [--skip-failure-path]
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websockets

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

TECH_TOKENS = [
    "ValueError",
    "TypeError",
    "KeyError",
    "Traceback",
    "unit_value",
    "working_capital",
    "wacc_annual_rate",
    "inventory_policies",
    "stockout_penalty",
    "unmet_penalty",
    "default_unmet",
    "solve_status",
    "status=",
    "JOB_",
    "OPTIMAL",
    "FEASIBLE",
    "INFEASIBLE",
    "TIMED_OUT",
    "SUCCEEDED",
    "FAILED",
]


class Cdp:
    """极简 CDP 客户端：send/evaluate/screenshot + console/异常事件收集。"""

    def __init__(self, ws: websockets.ClientConnection) -> None:
        self.ws = ws
        self._id = 0
        self._waiters: dict[int, asyncio.Future] = {}
        self.console: list[dict] = []
        self.exceptions: list[str] = []
        self._reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg:
                fut = self._waiters.pop(msg["id"], None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
                continue
            self._on_event(msg)

    def _on_event(self, msg: dict) -> None:
        method = msg.get("method")
        params = msg.get("params", {})
        if method == "Runtime.consoleAPICalled":
            text = " ".join(
                str(arg.get("value", arg.get("description", "")))
                for arg in params.get("args", [])
            )
            self.console.append({"type": params.get("type"), "text": text})
        elif method == "Runtime.exceptionThrown":
            detail = params.get("exceptionDetails", {})
            self.exceptions.append(
                f"{detail.get('text', '')} {detail.get('exception', {}).get('description', '')}".strip()
            )
        elif method == "Log.entryAdded":
            entry = params.get("entry", {})
            self.console.append(
                {
                    "type": f"log:{entry.get('level')}",
                    "text": entry.get("text", ""),
                    "url": entry.get("url"),
                }
            )

    async def send(self, method: str, params: dict | None = None, timeout: float = 60.0) -> dict:
        self._id += 1
        mid = self._id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiters[mid] = fut
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        msg = await asyncio.wait_for(fut, timeout)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result", {})

    async def evaluate(self, expression: str, timeout: float = 60.0):
        result = await self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
            timeout,
        )
        if result.get("exceptionDetails"):
            raise RuntimeError(
                "evaluate 失败: " + json.dumps(result["exceptionDetails"], ensure_ascii=False)[:400]
            )
        return result.get("result", {}).get("value")

    async def screenshot(self, path: Path) -> None:
        result = await self.send("Page.captureScreenshot", {"format": "png"})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(result["data"]))


JS_CLICK_BY_TEXT = """
(function (needle) {
  const nodes = Array.from(document.querySelectorAll('button'));
  const hit = nodes.find((node) => (node.textContent || '').includes(needle) && !node.disabled);
  if (!hit) return 'NOT_FOUND';
  hit.scrollIntoView({block: 'center'});
  hit.click();
  return 'CLICKED:' + (hit.textContent || '').trim().slice(0, 40);
})
"""

JS_HAS_TEXT = """
(function (needle) { return document.body.innerText.includes(needle); })
"""

JS_SET_INPUT_BY_LABEL = """
(function (labelText, value) {
  const labels = Array.from(document.querySelectorAll('label'));
  const hit = labels.find((node) => (node.textContent || '').includes(labelText));
  if (!hit) return 'LABEL_NOT_FOUND';
  const input = hit.querySelector('input');
  if (!input) return 'INPUT_NOT_FOUND';
  const proto = input instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype
    : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
  setter.call(input, value);
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.dispatchEvent(new Event('change', {bubbles: true}));
  return 'SET:' + labelText + '=' + value;
})
"""

JS_SCROLL_TO_TEXT = """
(function (needle) {
  const all = Array.from(document.querySelectorAll('h1,h2,h3,h4,p,div,span,li,td,section'));
  const hits = all.filter((node) => (node.textContent || '').includes(needle));
  if (!hits.length) return 'NOT_FOUND';
  hits.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
  hits[0].scrollIntoView({block: 'start'});
  return 'SCROLLED';
})
"""

JS_CHECK_PRESETS = """
(function (labels) {
  const nodes = Array.from(document.querySelectorAll('label'));
  const done = [];
  for (const text of labels) {
    const hit = nodes.find((node) => (node.textContent || '').includes(text));
    if (!hit) { done.push(text + ':NOT_FOUND'); continue; }
    const input = hit.querySelector('input[type=checkbox]');
    if (!input) { done.push(text + ':NO_CHECKBOX'); continue; }
    if (!input.checked) { input.click(); done.push(text + ':CHECKED'); }
    else { done.push(text + ':ALREADY'); }
  }
  return done.join(' | ');
})
"""

JS_FOCUS_INPUT_BY_LABEL = """
(function (labelText) {
  const labels = Array.from(document.querySelectorAll('label'));
  const exact = labels.find((node) => (node.textContent || '').trim() === labelText);
  const hit = exact || labels.find((node) => (node.textContent || '').includes(labelText));
  if (!hit) return 'LABEL_NOT_FOUND';
  const input = hit.querySelector('input');
  if (!input) return 'INPUT_NOT_FOUND';
  input.scrollIntoView({block: 'center'});
  input.focus();
  input.select();
  return 'FOCUSED';
})
"""

JS_READ_INPUT_BY_LABEL = """
(function (labelText) {
  const labels = Array.from(document.querySelectorAll('label'));
  const exact = labels.find((node) => (node.textContent || '').trim() === labelText);
  const hit = exact || labels.find((node) => (node.textContent || '').includes(labelText));
  if (!hit) return 'LABEL_NOT_FOUND';
  const input = hit.querySelector('input');
  return input ? String(input.value) : 'INPUT_NOT_FOUND';
})
"""

JS_FOCUS_TEXT = """
(function (needle) {
  const all = Array.from(document.querySelectorAll('body *'));
  const hits = all.filter(
    (node) =>
      (node.innerText || '').includes(needle) &&
      !Array.from(node.children).some((child) => (child.innerText || '').includes(needle))
  );
  if (!hits.length) return 'NOT_FOUND';
  const el = hits[0];
  el.scrollIntoView({block: 'center'});
  const rect = el.getBoundingClientRect();
  return 'FOCUSED:' + el.tagName + '.' + String(el.className || '') + '@top=' + Math.round(rect.top);
})
"""

class Runner:
    def __init__(self, cdp: Cdp, out: Path, base: str) -> None:
        self.cdp = cdp
        self.out = out
        self.base = base
        self.steps: list[dict] = []
        self.assertions: dict[str, bool] = {}

    async def click(self, needle: str, wait_text: str | None = None, timeout: float = 60.0) -> str:
        result = await self.cdp.evaluate(f"{JS_CLICK_BY_TEXT}({json.dumps(needle)})")
        if result == "NOT_FOUND":
            raise RuntimeError(f"按钮未找到：{needle}")
        if wait_text:
            await self.wait_text(wait_text, timeout)
        self.steps.append({"action": "click", "needle": needle, "result": result})
        return result

    async def set_input(self, label: str, value: str) -> str:
        """真实键入：先聚焦并全选，再用 CDP Input.insertText 触发 React onChange。"""
        focus = str(await self.cdp.evaluate(f"{JS_FOCUS_INPUT_BY_LABEL}({json.dumps(label)})"))
        if focus.startswith(("LABEL_NOT_FOUND", "INPUT_NOT_FOUND")):
            self.steps.append({"action": "set_input", "label": label, "value": value, "result": focus})
            return focus
        await self.cdp.send("Input.insertText", {"text": value})
        await asyncio.sleep(0.4)
        read_back = await self.read_input(label)
        result = f"TYPED:{label}={value};read_back={read_back}"
        self.steps.append({"action": "set_input", "label": label, "value": value, "result": result})
        return result

    async def read_input(self, label: str) -> str:
        return str(await self.cdp.evaluate(f"{JS_READ_INPUT_BY_LABEL}({json.dumps(label)})"))

    async def check_presets(self, labels: list[str]) -> str:
        result = str(await self.cdp.evaluate(f"{JS_CHECK_PRESETS}({json.dumps(labels)})"))
        self.steps.append({"action": "check_presets", "labels": labels, "result": result})
        return result

    async def wait_progress_stable(self, needle: str, timeout: float = 240.0, quiet: float = 12.0) -> str:
        """等待包含 needle 的进度行出现，并在其文本连续 quiet 秒不变后返回。"""
        deadline = time.monotonic() + timeout
        last_text = ""
        last_change = time.monotonic()
        while time.monotonic() < deadline:
            body = await self.body_text()
            line = next((item for item in body.split("\n") if needle in item), "")
            if line != last_text:
                last_text = line
                last_change = time.monotonic()
            elif line and time.monotonic() - last_change >= quiet:
                return line
            await asyncio.sleep(2.0)
        return last_text

    async def wait_text(self, needle: str, timeout: float = 60.0, absent: bool = False) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = bool(await self.cdp.evaluate(f"{JS_HAS_TEXT}({json.dumps(needle)})"))
            if found != absent:
                return True
            await asyncio.sleep(1.0)
        return False

    async def body_text(self) -> str:
        return str(await self.cdp.evaluate("document.body.innerText"))

    async def shot(self, name: str, scroll_to: str | None = None) -> None:
        if scroll_to:
            await self.cdp.evaluate(f"{JS_SCROLL_TO_TEXT}({json.dumps(scroll_to)})")
            await asyncio.sleep(0.6)
        path = self.out / "shots" / name
        await self.cdp.screenshot(path)
        self.steps.append({"action": "screenshot", "file": f"shots/{name}"})

    async def scroll_top(self) -> None:
        await self.cdp.evaluate(
            "(function () { window.scrollTo(0, 0); const m = document.querySelector('main');"
            " if (m) { m.scrollTo(0, 0); } return 'TOP'; })()"
        )
        await asyncio.sleep(0.5)

    async def focus_text(self, needle: str) -> str:
        """把包含 needle 的最内层元素滚动到视口中央，返回定位信息（用于取证截图）。"""
        result = str(await self.cdp.evaluate(f"{JS_FOCUS_TEXT}({json.dumps(needle)})"))
        await asyncio.sleep(0.6)
        self.steps.append({"action": "focus_text", "needle": needle, "result": result})
        return result

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.assertions[name] = bool(ok)
        self.steps.append({"action": "assert", "name": name, "ok": bool(ok), "detail": detail})

    def scan_tokens(self, text: str) -> dict[str, dict]:
        hits: dict[str, dict] = {}
        for token in TECH_TOKENS:
            count = text.count(token)
            if count:
                index = text.index(token)
                hits[token] = {
                    "count": count,
                    "context": text[max(0, index - 60) : index + 80].replace("\n", " ⏎ "),
                }
        return hits


def find_edge() -> str:
    for candidate in EDGE_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("未找到 msedge.exe")


def wait_for_devtools(port: int, timeout: float = 40.0) -> str:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return target["webSocketDebuggerUrl"]
        except Exception as exc:  # noqa: BLE001 - 启动期轮询，异常统一记录
            last_error = exc
        time.sleep(0.5)
    raise RuntimeError(f"DevTools 未就绪：{last_error}")


async def run_flow(cdp: Cdp, out: Path, base: str, skip_failure_path: bool) -> dict:
    runner = Runner(cdp, out, base)

    await cdp.send("Page.enable")
    await cdp.send("Runtime.enable")
    await cdp.send("Log.enable")
    await cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
    )

    await cdp.send("Page.navigate", {"url": base + "/"})
    await runner.wait_text("决策总览与方案对比", 60)
    await asyncio.sleep(3.0)  # 等工程同步完成
    await runner.shot("01-landing.png")

    await runner.click("高管决策闭环", "读取已保存版本", 30)
    await runner.click("读取已保存版本", "已确认，可用于正式流程", 30)
    await runner.click("刷新任务列表", "加入对比（", 30)
    await runner.shot("02-jobs-listed.png", scroll_to="或选择既有已解方案加入对比")

    await runner.click("加入对比（", "移出对比", 30)
    await runner.click("一键压测", "压测任务已提交", 30)
    stress_ok = await runner.wait_text("100.00% / 100.00% / 100.00%", 120)
    runner.check("stress_completed", stress_ok, "准时交付率 P10/P50/P90 回填")
    await runner.shot("03-stress-done.png", scroll_to="② 方案生成与一键压测")

    await runner.click("对比 AOP 缺口", "口径判定进度", 60)
    await asyncio.sleep(1.0)
    text = await runner.body_text()
    runner.check("p0_2_no_yen_zero", "缺少毛利口径，无法计算" in text, "可加项合计显示中文缺失提示")
    runner.check("p0_2_no_yen_zero_literal", "可加项合计：¥0" not in text, "不出现 ¥0 合计")
    runner.check("p1_1_incomplete_status", "口径不全，待补证" in text, "经营状态为口径不全")
    runner.check("p1_1_progress", "1/4 项已判定，3 项待补口径" in text, "判定进度计数")
    runner.check(
        "p1_1_no_maintain_plan",
        "维持当前方案" not in text and "各项口径均达标" not in text,
        "不出现达标/维持方案话术",
    )
    runner.check("p1_1_action_first", "待补齐口径" in text, "行动建议首条为待补齐口径")
    await runner.shot("04-gap-card.png", scroll_to="③ AOP 缺口瀑布与方案权衡卡")
    await runner.shot("05-gap-actions.png", scroll_to="行动建议（按确定性规则生成）")

    clean_hits = runner.scan_tokens(text)
    runner.check("p2_1_clean_no_tech_terms", not clean_hits, json.dumps(clean_hits, ensure_ascii=False))
    clean_console = [rec for rec in cdp.console if rec["type"] in {"error", "log:error"}]
    clean_exceptions = list(cdp.exceptions)
    runner.check("clean_console_errors_zero", not clean_console and not clean_exceptions, "干净会话 consoleErrors=0")
    await runner.shot("06-dual-gate.png", scroll_to="④ 双门禁（分开判定，不互相顶替）")

    await runner.click("生成分权式 AI 质询", "必答质询项（", 120)
    await asyncio.sleep(2.0)
    await runner.shot("07-governance.png", scroll_to="⑤ 分权式 AI 质询与决策简报导出")

    await runner.click("导出高管决策简报（网页版）", "简报已生成", 120)
    await runner.click("导出核对包（表格）", "下载核对包（表格）", 120)
    await asyncio.sleep(2.0)
    await runner.shot("08-exports.png", scroll_to="⑤ 分权式 AI 质询与决策简报导出")

    failure: dict = {"skipped": True}
    if not skip_failure_path:
        failure = {"skipped": False}
        try:
            failure["presets"] = await runner.check_presets(["利润优先", "现金流优先", "交付韧性优先"])
            await asyncio.sleep(1.5)
            wacc_label = "库存资金成本年化率（须大于 0）"
            service_label = "服务水平下限（0–1 之间）"
            await runner.set_input(wacc_label, "0.08")
            await runner.set_input(service_label, "0.95")
            await asyncio.sleep(1.0)
            failure["param_wacc"] = await runner.read_input(wacc_label)
            failure["param_service"] = await runner.read_input(service_label)
            await runner.click("按所选预设发起批跑", None, 30)
            launched = await runner.wait_text("批跑进度", 45)
            if not launched:
                text_blocked = await runner.body_text()
                failure["launch_blocked"] = True
                failure["launch_banner"] = [
                    line
                    for line in text_blocked.split("\n")
                    if "批跑" in line or "必填" in line or "未确认" in line or "失败" in line
                ][:10]
                failure["tech_hits_launch_blocked"] = runner.scan_tokens(text_blocked)
                await runner.scroll_top()
                await runner.shot("09-launch-blocked.png")
            else:
                failure["progress_line"] = await runner.wait_progress_stable("批跑进度", 300, 15)
                text2 = await runner.body_text()
                failure["plan_error_text"] = [
                    line for line in text2.split("\n") if "数据校验未通过" in line or "失败" in line
                ][:12]
                failure["tech_hits_after_failure"] = runner.scan_tokens(text2)
                await runner.shot("09-plan-errors.png", scroll_to="② 方案生成与一键压测")
                await runner.click("对比 AOP 缺口", None, 30)
                banner_ok = await runner.wait_text("未产出已解方案", 25)
                failure["banner_detected"] = banner_ok
                failure["banner_locator"] = await runner.focus_text("未产出已解方案")
                await runner.shot("10-gap-blocked-banner.png")
                await asyncio.sleep(1.0)
                text3 = await runner.body_text()
                failure["banner_text"] = [
                    line for line in text3.split("\n") if "未产出已解方案" in line or "缺口评估只接受" in line
                ][:6]
                failure["tech_hits_banner"] = runner.scan_tokens(text3)
                await runner.shot("11-gap-section-after-block.png", scroll_to="③ AOP 缺口瀑布与方案权衡卡")
        except Exception as exc:  # noqa: BLE001 - 失败路径仅取证，异常如实记录
            failure["error"] = f"{type(exc).__name__}: {exc}"

    return {
        "base": base,
        "viewport": {"width": 1440, "height": 900},
        "steps": runner.steps,
        "assertions": runner.assertions,
        "clean_path": {
            "tech_token_hits": clean_hits,
            "console_errors": clean_console,
            "exceptions": clean_exceptions,
        },
        "failure_path": failure,
        "console_all": cdp.console,
        "exceptions_all": cdp.exceptions,
    }


async def main_async(args: argparse.Namespace) -> int:
    out = Path(args.out)
    (out / "shots").mkdir(parents=True, exist_ok=True)
    profile = Path(args.profile)
    if profile.exists():
        shutil.rmtree(profile, ignore_errors=True)
    profile.mkdir(parents=True, exist_ok=True)

    edge = find_edge()
    proc = subprocess.Popen(  # noqa: S603 - 固定本机 Edge 路径
        [
            edge,
            "--headless=new",
            f"--remote-debugging-port={args.port}",
            f"--user-data-dir={profile}",
            "--window-size=1440,900",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--hide-scrollbars",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = wait_for_devtools(args.port)
        async with websockets.connect(ws_url, max_size=None) as ws:
            cdp = Cdp(ws)
            report = await run_flow(cdp, out, args.base.rstrip("/"), args.skip_failure_path)
            report["edge"] = edge
            report["devtools_port"] = args.port
            report["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            (out / "e2e-headless-report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            failed = [name for name, ok in report["assertions"].items() if not ok]
            print("ASSERTIONS_FAILED:", json.dumps(failed, ensure_ascii=False))
            print("REPORT:", out / "e2e-headless-report.json")
            return 0 if not failed else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover - 兜底清理
            proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="审计修复 v1 隔离前端复验取证")
    parser.add_argument("--out", required=True, help="证据输出目录")
    parser.add_argument("--base", default="http://127.0.0.1:8137", help="隔离服务地址")
    parser.add_argument("--port", type=int, default=9333, help="DevTools 端口")
    parser.add_argument(
        "--profile",
        default=r"C:\Temp\edge_audit_v1_profile",
        help="临时浏览器配置目录（隔离，不触碰用户 profile）",
    )
    parser.add_argument("--skip-failure-path", action="store_true", help="跳过失败路径取证")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
