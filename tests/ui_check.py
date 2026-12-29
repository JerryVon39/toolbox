#!/usr/bin/env python
"""Toolbox UI 巡检（Playwright chromium headless）。

覆盖：
  * 首页渲染（23 工具卡 / 5 分组 / 引擎状态条 / 主题令牌）
  * 23 个工具 hash 路由逐页渲染、标题、输入/结果面板、规格条、空态、无横向滚动
  * 深色主题 / 移动端 390x844 截图
  * 命令面板 Ctrl+K、历史抽屉
  * 3 条真实流程（图片转换 / 二维码 / 校验和）→ 结果卡截图
  * 全流程 console error / pageerror 收集
截图输出：screenshots/qa/{home-light,home-dark,home-mobile,tool-*,result-*}.png

用法：
    py tests/make_fixtures.py
    py tests/ui_check.py                       # 自动启动 5099 服务
    py tests/ui_check.py --base http://127.0.0.1:5000
    $env:TEST_BASE="http://127.0.0.1:5000"; py tests/ui_check.py

退出码：0 = 无 FAIL；1 = 有 FAIL；2 = 基础设施错误（服务/夹具/Playwright 不可用）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _harness as H  # noqa: E402

try:
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import TimeoutError as PWTimeoutError
    from playwright.sync_api import expect, sync_playwright

    PW_IMPORT_ERROR = None
except Exception as exc:  # noqa: BLE001
    PW_IMPORT_ERROR = exc
    PWError = Exception  # type: ignore
    PWTimeoutError = Exception  # type: ignore
    sync_playwright = None  # type: ignore

# (tool id, 中文名, 分组, 是否有文件输入) —— 与 docs/TOOLS.md、DESIGN.md §4 一致
TOOLS = [
    ("transcribe", "语音识别", "voice", True),
    ("convert", "格式转换", "media", True),
    ("audio-trim", "音频裁剪", "media", True),
    ("pitch-speed", "变速变调", "media", True),
    ("video-gif", "视频转 GIF", "media", True),
    ("extract-frames", "视频截帧", "media", True),
    ("burn-subtitles", "字幕烧录", "media", True),
    ("subtitle-convert", "字幕格式转换", "media", True),
    ("doc-convert", "文档转换", "document", True),
    ("ocr", "图片转文字", "document", True),
    ("pdf-merge", "PDF 合并", "document", True),
    ("pdf-split", "PDF 拆分", "document", True),
    ("pdf-pages", "PDF 页面管理", "document", True),
    ("pdf-extract", "提取文本", "document", True),
    ("pdf-compress", "PDF 压缩", "document", True),
    ("image-convert", "图片格式转换", "image", True),
    ("image-resize", "图片缩放", "image", True),
    ("image-to-pdf", "图片转 PDF", "image", True),
    ("text-encoding", "编码转换", "text", True),
    ("csv-to-json", "CSV 转 JSON", "text", True),
    ("json-to-csv", "JSON 转 CSV", "text", True),
    ("qrcode", "二维码", "text", False),
    ("checksum", "文件校验", "text", True),
    ("markdown", "Markdown 预览", "text", False),
]
GROUPS = [("voice", "语音", 1), ("media", "音视频", 7), ("document", "文档", 6),
          ("image", "图片", 3), ("text", "文本与工具", 6)]
FLOWS = [
    ("image-convert", "sample.png", None),
    ("qrcode", None, "https://example.com/toolbox-qa"),
    ("checksum", "sample.txt", None),
]


class UI:
    """一个 page + 当前步骤标签 + console error 收集器。"""

    def __init__(self, page, base: str, reporter: H.Reporter, *, isolated: bool):
        self.isolated = isolated
        self.page = page
        self.base = base
        self.rep = reporter
        self.console_errors: list[str] = []
        # 浏览器对失败请求（如错误态用例故意触发的 400）会打印
        # "Failed to load resource: ... 400" 网络日志，这不是应用 console.error，
        # 单独归类，避免把预期的 4xx 误判为前端错误。
        self.network_logs: list[str] = []
        self.state = {"step": "boot"}
        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)
        page.on("requestfailed", self._on_resource_error)

    def _on_resource_error(self, request):
        # A navigation can cancel an in-flight request. Other static asset
        # failures must not be grouped with expected API failure responses.
        if (request.resource_type in {"script", "stylesheet"}
                and request.failure != "net::ERR_ABORTED"):
            self.console_errors.append(f"{self.state['step']} :: {request.url} {request.failure}")

    # -- 事件
    def _on_console(self, msg):
        if msg.type != "error":
            return
        text = msg.text or ""
        if text.startswith("Failed to load resource"):
            try:
                location = msg.location or {}
                url = location.get("url", "") if isinstance(location, dict) else ""
            except Exception:  # noqa: BLE001
                url = ""
            self.network_logs.append(
                "%s :: %s%s" % (self.state["step"], text, (" [%s]" % url) if url else "")
            )
            return
        self.console_errors.append("%s :: %s" % (self.state["step"], text))

    def _on_pageerror(self, exc):
        self.console_errors.append("%s :: pageerror: %s" % (self.state["step"], exc))

    # -- 步骤
    def step(self, name: str) -> int:
        self.state["step"] = name
        return len(self.console_errors)

    def errors_since(self, index: int) -> list[str]:
        return self.console_errors[index:]

    def check_no_console(self, label: str, index: int):
        errors = self.errors_since(index)
        if errors:
            raise AssertionError(
                "%s 出现 %d 条 console error：\n%s"
                % (label, len(errors), "\n".join(errors[:20]))
            )

    # -- 动作
    def goto(self, path: str, selector: str | None = None, timeout: int = 25000):
        url = self.base + path
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        except PWTimeoutError:
            raise AssertionError("页面加载超时：%s（url=%s）" % (path, self.page.url))
        if selector:
            try:
                self.page.wait_for_selector(selector, state="visible", timeout=timeout)
            except PWTimeoutError:
                text = ""
                try:
                    text = self.page.locator("body").inner_text(timeout=2000)[:400]
                except Exception:  # noqa: BLE001
                    pass
                raise AssertionError(
                    "等待选择器失败：%s（url=%s）\n页面文本片段：%r"
                    % (selector, self.page.url, text)
                )
        self.page.wait_for_timeout(250)

    def shot(self, filename: str, full_page: bool = True) -> Path:
        H.SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        path = H.SCREENSHOTS / filename
        self.page.screenshot(path=str(path), full_page=full_page)
        return path

    def shot_on_failure(self, filename: str):
        try:
            self.shot("fail-" + filename + ".png")
        except Exception:  # noqa: BLE001
            pass

    def overflow(self) -> tuple[bool, int, int]:
        values = self.page.evaluate(
            "() => [document.documentElement.scrollWidth, "
            "document.documentElement.clientWidth]"
        )
        scroll_width, client_width = int(values[0]), int(values[1])
        return scroll_width > client_width + 2, scroll_width, client_width


def abort_pending(routes):
    """Release artificial delays even if the client cancelled its request first."""
    for route in routes:
        try:
            route.abort()
        except PWError as exc:
            if "Route is already handled" not in str(exc):
                raise


def guarded(ui: UI, filename: str, fn):
    """失败时补一张截图再抛出，便于定位视觉问题。"""

    def wrapper():
        try:
            return fn()
        except Exception:
            ui.shot_on_failure(filename)
            raise

    return wrapper


# ------------------------------------------------------------------ 各检查
def check_home(ui: UI):
    page = ui.page
    ui.goto("/", ".home")
    # 先落盘首页浅色截图，避免后续断言失败导致缺少交付截图
    ui.shot("home-light.png")
    title = page.title()
    if "工具箱" not in title and "toolbox" not in title.lower():
        raise AssertionError("页面标题缺少应用名：%r" % title)
    cards = page.locator(".tool-card")
    if cards.count() != len(TOOLS):
        raise AssertionError("首页工具卡数量 %d != %d" % (cards.count(), len(TOOLS)))
    expect(page.locator("#onlyReady")).to_be_enabled(timeout=15000)
    expect(page.locator("#readyCount")).to_contain_text("/" + str(len(TOOLS)))
    expect(page.locator(".sidebar .nav-item")).to_have_count(7)
    expect(page.locator("#homeSearch")).to_be_visible()
    assert not page.locator("[data-assistant-open], #assistant").count()
    if page.locator(".topbar-actions .icon-btn").count() < 2:
        raise AssertionError("topbar 操作按钮不足（应有历史和主题）")
    # 主题令牌是否真的加载
    accent = page.evaluate(
        "() => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()"
    )
    if not accent:
        raise AssertionError("CSS 令牌 --accent 未定义（tokens.css 未加载？）")
    body_bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
    if body_bg in ("rgb(255, 255, 255)", "rgba(0, 0, 0, 0)"):
        raise AssertionError("页面底色不应为纯白/透明（DESIGN.md §2.1）：%r" % body_bg)
    ok, scroll_width, client_width = ui.overflow()
    if ok:
        raise AssertionError(
            "首页出现横向滚动：scrollWidth=%d > clientWidth=%d" % (scroll_width, client_width)
        )


def check_catalog(ui: UI):
    page = ui.page
    ui.goto("/", ".home")
    for group in sorted({t[2] for t in TOOLS}):
        page.click('[data-nav-group="%s"]' % group)
        expected = [t[0] for t in TOOLS if t[2] == group]
        cards = page.locator(".tool-card")
        expect(cards).to_have_count(len(expected))
        assert cards.evaluate_all("items => items.map(item => item.dataset.tool)") == expected
    page.click('[data-nav-group="all"]')
    expect(page.locator(".tool-card")).to_have_count(len(TOOLS))
    search = page.locator("#homeSearch")
    search.fill("不存在的工具")
    expect(page.locator(".tool-card")).to_have_count(0)
    page.click(".catalog-empty button")
    expect(search).to_be_focused()
    search.fill("qrcode")
    expect(page.locator(".tool-card")).to_have_count(1)
    search.press("Escape")
    expect(page.locator(".tool-card")).to_have_count(len(TOOLS))
    if not ui.isolated:
        return
    expect(page.locator(".shortcut")).to_have_count(3)
    with page.expect_response("**/api/preferences/favorites") as saved:
        page.click('.tool-grid [data-pin="qrcode"]')
    assert saved.value.ok
    expect(page.locator(".shortcut").first).to_have_attribute("data-tool", "qrcode")
    page.evaluate("localStorage.removeItem('toolbox.favorites')")
    page.reload()
    page.click('[data-nav-group="favorites"]')
    expect(page.locator(".tool-card")).to_have_count(4)
    for _ in range(4):
        page.locator(".tool-grid .pin").first.click()
    expect(page.locator(".catalog-empty")).to_contain_text("还没有收藏")
    page.reload()
    expect(page.locator(".tool-card")).to_have_count(0)
    page.click(".catalog-empty a")
    for tool in ["checksum", "image-convert", "pdf-merge"]:
        page.click('.tool-grid [data-pin="%s"]' % tool)
    page.click('.shortcut[data-tool="pdf-merge"]')
    expect(page.locator('.tool-view[data-tool="pdf-merge"]')).to_be_visible()


def check_route(ui: UI, tool_id: str, name: str):
    page = ui.page
    selector = '.tool-view[data-tool="%s"]' % tool_id
    ui.goto("/#/tool/" + tool_id, selector)
    title_locator = page.locator(".tool-view .tool-title")
    if title_locator.count() == 0:
        raise AssertionError("缺少工具标题 .tool-title")
    title = title_locator.first.inner_text().strip()
    if title != name:
        raise AssertionError("工具标题应为 %r，实际 %r" % (name, title))
    if page.locator(".tool-head .eyebrow").count() < 1:
        raise AssertionError("缺少 eyebrow 面包屑")
    if page.locator(".tool-specs .spec").count() < 2:
        raise AssertionError("规格条 .tool-specs .spec 少于 2 项")
    if page.locator(".panel-input").count() < 1:
        raise AssertionError("缺少输入面板 .panel-input")
    if page.locator(".panel-result").count() < 1:
        raise AssertionError("缺少结果面板 .panel-result")
    if page.locator(".tool-view .btn-primary, .tool-view [data-run]").count() < 1:
        raise AssertionError("缺少主按钮 .btn-primary / [data-run]")
    if page.locator(".empty").count() < 1:
        raise AssertionError("结果面板缺少空态 .empty")
    if page.locator(".panel-tag").count() < 2:
        raise AssertionError("面板缺少输入状态或历史记录入口")
    expect(page.locator(".panel-input .panel-tag")).not_to_be_empty()
    expect(page.locator(".panel-result").get_by_role("button", name="历史记录")).to_be_visible()
    ok, scroll_width, client_width = ui.overflow()
    if ok:
        raise AssertionError(
            "工具页出现横向滚动：scrollWidth=%d > clientWidth=%d" % (scroll_width, client_width)
        )
    ui.shot("tool-%s.png" % tool_id)


def check_dark(ui: UI):
    page = ui.page
    ui.goto("/", ".home")
    page.evaluate("() => localStorage.setItem('toolbox.theme', 'dark')")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".home", state="visible", timeout=20000)
    page.wait_for_timeout(250)
    theme = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
    if theme != "dark":
        raise AssertionError(
            "localStorage 设置 dark 后 data-theme=%r（应在 <head> 内联脚本生效）" % theme
        )
    bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
    numbers = [int(x) for x in re.findall(r"\d+", bg)[:3]]
    if len(numbers) == 3 and sum(numbers) > 300:
        raise AssertionError("深色主题底色过亮：%r" % bg)
    ui.shot("home-dark.png")
    # 还原浅色，避免影响后续截图
    page.evaluate("() => localStorage.removeItem('toolbox.theme')")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".home", state="visible", timeout=20000)
    page.wait_for_timeout(200)


def check_mobile(ui: UI):
    page = ui.page
    page.set_viewport_size({"width": 390, "height": 844})
    try:
        ui.goto("/", ".home")
        ok, scroll_width, client_width = ui.overflow()
        if ok:
            raise AssertionError(
                "移动端首页横向滚动：scrollWidth=%d > clientWidth=%d"
                % (scroll_width, client_width)
            )
        ui.shot("home-mobile.png")
        page.locator(".category-picker").select_option("image")
        expect(page.locator(".tool-card")).to_have_count(3)
        expect(page.locator(".featured")).to_be_hidden()
        ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
        ok, scroll_width, client_width = ui.overflow()
        if ok:
            raise AssertionError(
                "移动端工具页横向滚动：scrollWidth=%d > clientWidth=%d"
                % (scroll_width, client_width)
            )
        if not page.locator(".panel-input").first.is_visible():
            raise AssertionError("移动端输入面板不可见")
        ui.shot("tool-image-convert-mobile.png")
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})


def check_palette(ui: UI):
    page = ui.page
    ui.goto("/", ".home")
    page.keyboard.press("Control+k")
    try:
        page.wait_for_selector(".palette", state="visible", timeout=5000)
    except PWTimeoutError:
        raise AssertionError("Ctrl+K 未打开命令面板 .palette")
    search = page.locator(".palette-input").first
    if search.count() == 0:
        search = page.locator(".palette-search input").first
    if search.count() == 0:
        raise AssertionError("命令面板缺少输入框 .palette-input")
    search.fill("图片")
    page.wait_for_timeout(300)
    items = page.locator(".palette-item")
    if items.count() < 1:
        raise AssertionError("命令面板搜索「图片」无结果 .palette-item")
    ui.shot("palette-open.png", full_page=False)
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)
    if "#/tool/" not in page.url:
        raise AssertionError("命令面板 Enter 未导航到工具页，url=%r" % page.url)
    if page.locator(".palette").count() and page.locator(".palette").first.is_visible():
        page.keyboard.press("Escape")


def check_reduced_height(ui: UI):
    """Emulate a shrinking layout viewport. A physical soft keyboard still needs device QA."""
    page = ui.page
    session = page.context.new_cdp_session(page)
    try:
        page.set_viewport_size({"width": 360, "height": 760})
        ui.goto("/", ".home")
        page.keyboard.press("Control+k")
        field = page.locator("#paletteInput")
        expect(field).to_be_focused()
        page.set_viewport_size({"width": 360, "height": 340})
        session.send("Input.imeSetComposition", {"text": "tupian", "selectionStart": 6, "selectionEnd": 6})
        expect(field).to_have_value("tupian")
        session.send("Input.insertText", {"text": "图片"})
        expect(field).to_have_value("图片")
        expect(field).to_be_focused()
        expect(field).to_be_in_viewport(ratio=1)
        expect(page.locator("#paletteList .palette-item").first).to_be_in_viewport()
        assert page.locator("#paletteList").evaluate("el => el.clientHeight >= 44")
        ui.shot("palette-reduced-height.png", full_page=False)
        page.keyboard.press("Enter")
        page.wait_for_url("**/#/tool/**", timeout=5000)
    finally:
        session.detach()
        page.set_viewport_size({"width": 1440, "height": 900})
        ui.goto("/", ".home")


def check_history_search(ui: UI):
    page = ui.page
    long_name = "测试长文件名_" * 12 + "版本二.WEBP"
    pattern = "**/api/history?*"
    records = [{
        "id": str(i), "tool": "image-convert", "tool_name": "图片格式转换", "title": f"样本 {i}",
        "created_at": f"2025-05-{12 if i < 20 else 11}T14:30:00",
        "files": [{"name": long_name if i == 31 else f"图片{i}.png", "url": f"/fixture/{i}", "size_bytes": 8192}],
    } for i in range(32)]

    def history(route):
        route.fulfill(json={"ok": True, "data": {"items": records, "total": len(records)}})

    page.route(pattern, history)
    try:
        ui.goto("/?qa=history-search#/tool/image-convert", ".panel-result")
        page.locator(".panel-result .panel-tag").click()
        drawer = page.locator("#historyDrawer")
        search = drawer.get_by_role("searchbox")
        items = drawer.locator(".history-item")
        expect(items).to_have_count(30)
        expect(drawer.locator(".history-day")).to_have_count(2)
        search.fill("版本二.webp")
        expect(items).to_have_count(1)
        expect(items.locator("[download]")).to_have_attribute("download", long_name)
        expect(drawer.locator("#historyClear")).to_be_disabled()
        expect(drawer.locator(".history-more")).to_have_count(0)
        page.set_viewport_size({"width": 360, "height": 760})
        assert page.locator("#sidebar").evaluate("el => getComputedStyle(el).visibility === 'hidden'")
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        page.wait_for_function("""() => {
            const drawer = document.getElementById('historyDrawer');
            return getComputedStyle(drawer).opacity === '1' &&
                drawer.contains(document.elementFromPoint(24, 96));
        }""")
        assert drawer.locator(".drawer-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        expect(items.locator("a[download]")).to_be_in_viewport()
        ui.shot("history-search-mobile.png", full_page=False)
        search.focus()
        page.set_viewport_size({"width": 360, "height": 340})
        expect(search).to_be_focused()
        expect(search).to_be_in_viewport(ratio=1)
        expect(drawer.locator("#historyClose")).to_be_in_viewport(ratio=1)
        assert drawer.locator("#historyBody").evaluate("el => el.clientHeight >= 44")
        items.locator("a[download]").scroll_into_view_if_needed()
        expect(items.locator("a[download]")).to_be_in_viewport()
        ui.shot("history-reduced-height.png", full_page=False)
        page.set_viewport_size({"width": 360, "height": 760})
        search.fill("搜索无结果")
        drawer.get_by_role("button", name="清除搜索").click()
        expect(search).to_be_focused()
        expect(drawer.locator("#historyClear")).to_be_enabled()
        search.fill("图片格式转换")
        drawer.locator(".history-more").click()
        expect(items).to_have_count(32)
        search.fill("样本 18")
        expect(items).to_have_count(1)
        drawer.locator("#historyClose").click()
        page.locator(".panel-result .panel-tag").click()
        expect(search).to_have_value("")
        expect(items).to_have_count(30)
    finally:
        page.unroute(pattern, history)
        page.set_viewport_size({"width": 1440, "height": 900})
        ui.goto("/", ".home")


def check_history_drawer(ui: UI):
    """历史抽屉（topbar #historyBtn）—— 检查前面真实流程写入的记录可展示。"""
    page = ui.page
    ui.goto("/", ".home")
    page.click("#historyBtn")
    try:
        page.wait_for_selector('#historyDrawer.is-open[aria-hidden="false"]', timeout=5000)
    except PWTimeoutError:
        raise AssertionError("点击 #historyBtn 未打开历史抽屉（.is-open + aria-hidden=false）")
    page.wait_for_timeout(400)
    try:
        items = page.locator("#historyDrawer .history-item")
        # 干净历史下：image-convert + qrcode 两条真实流程写历史；
        # checksum 为 fields 结果、按 Lead 口径不写历史（markdown 同理）。
        if items.count() < 2:
            raise AssertionError(
                "历史抽屉项数 %d < 2（image-convert + qrcode 两条流程应写入历史）"
                % items.count()
            )
        ui.shot("history-open.png", full_page=False)
    finally:
        # 无论断言是否通过都关闭抽屉，避免遮挡后续步骤（历史上这里曾导致级联失败）
        if page.locator("#historyDrawer.is-open").count():
            page.keyboard.press("Escape")
            try:
                page.wait_for_selector(
                    "#historyDrawer.is-open", state="detached", timeout=3000
                )
            except PWTimeoutError:
                pass


def check_error_state(ui: UI):
    """错误态：上传扩展名合法但内容损坏的 png（前端 accept 通过、服务端 4xx），
    检查 .result-card.is-error + 中文可操作文案 + 输入保留。"""
    page = ui.page
    ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
    # 防御：关闭可能遗留的覆盖层（历史抽屉/命令面板/助手），确保点击不被遮挡
    if page.locator(
        "#historyDrawer.is-open, .palette:not([hidden])"
    ).count():
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
    file_input = page.locator('.tool-view input[type="file"]').first
    if file_input.count() == 0:
        raise AssertionError("工具页缺少文件输入 input[type=file]")
    broken = H.fixture("broken.png")
    file_input.set_input_files(str(broken))
    page.wait_for_timeout(400)
    if broken.name not in page.locator(".tool-view").inner_text():
        raise AssertionError("选择损坏图片后界面未显示文件名 %r" % broken.name)
    run = page.locator('.tool-view [data-run], .tool-view .btn-primary').first
    if run.count() == 0:
        raise AssertionError("找不到运行按钮")
    if run.is_disabled():
        raise AssertionError(
            "扩展名合法的损坏图片不应被前端 disabled（应由服务端返回 4xx 并展示错误态）"
        )
    run.click()
    try:
        page.wait_for_selector(".result-card.is-error", state="visible", timeout=60000)
    except PWTimeoutError:
        toast = ""
        try:
            toast = page.locator(".toast").first.inner_text(timeout=1000)
        except Exception:  # noqa: BLE001
            pass
        raise AssertionError("错误文件未渲染 .result-card.is-error；toast=%r" % toast)
    error_text = ""
    try:
        error_text = page.locator(".result-error").first.inner_text(timeout=3000)
    except Exception:  # noqa: BLE001
        pass
    if not H.has_cjk(error_text) or len(error_text.strip()) < 4:
        raise AssertionError("错误文案缺失或不是中文可操作句子：%r" % error_text)
    if "准备" not in error_text and "重试" not in error_text and "请" not in error_text:
        raise AssertionError("错误文案未说明「怎么办」：%r" % error_text)
    body_text = page.locator(".tool-view").inner_text()
    if "broken.png" not in body_text:
        raise AssertionError("错误后未保留输入文件（用户无法直接重试）")
    ui.shot("result-error.png")


def run_flow(ui: UI, tool_id: str, upload: str | None, text: str | None):
    page = ui.page
    ui.goto("/#/tool/" + tool_id, '.tool-view[data-tool="%s"]' % tool_id)
    if upload:
        file_input = page.locator('.tool-view input[type="file"]').first
        if file_input.count() == 0:
            raise AssertionError("工具页缺少文件输入 input[type=file]")
        path = H.fixture(upload)
        file_input.set_input_files(str(path))
        page.wait_for_timeout(400)
        body_text = page.locator(".tool-view").inner_text()
        if path.name not in body_text:
            raise AssertionError("选择文件后界面未显示文件名 %r" % path.name)
    if text:
        textarea = page.locator(".tool-view textarea").first
        if textarea.count() == 0:
            raise AssertionError("工具页缺少 textarea 输入")
        textarea.fill(text)
        page.wait_for_timeout(200)
    run = page.locator('.tool-view [data-run], .tool-view .btn-primary').first
    if run.count() == 0:
        raise AssertionError("找不到运行按钮 [data-run]/btn-primary")
    if run.is_disabled():
        raise AssertionError("输入已就绪但主按钮仍为 disabled")
    run.click()
    try:
        page.wait_for_selector(".result-card", state="visible", timeout=90000)
    except PWTimeoutError:
        status_text = ""
        try:
            status_text = page.locator(".status-line").first.inner_text(timeout=1000)
        except Exception:  # noqa: BLE001
            pass
        toasts = ""
        try:
            toasts = page.locator(".toast").first.inner_text(timeout=1000)
        except Exception:  # noqa: BLE001
            pass
        raise AssertionError(
            "90s 内未出现结果卡 .result-card；status=%r toast=%r" % (status_text, toasts)
        )
    card = page.locator(".result-card").first
    card_class = card.get_attribute("class") or ""
    if "is-error" in card_class:
        try:
            message = page.locator(".result-error").first.inner_text(timeout=2000)
        except Exception:  # noqa: BLE001
            message = "(无 .result-error 文案)"
        raise AssertionError("结果卡为错误态：%s" % message)
    if tool_id in ("image-convert", "qrcode"):
        try:
            page.wait_for_function(
                "() => { const img = document.querySelector('.result-card img'); "
                "return !!img && img.complete && img.naturalWidth > 0; }",
                timeout=15000,
            )
        except PWTimeoutError:
            raise AssertionError("结果面板中的图片预览未成功加载")
    if tool_id == "checksum":
        content = card.inner_text().lower()
        for needle in ("md5", "sha256"):
            if needle not in content:
                raise AssertionError("校验结果缺少 %s：%r" % (needle.upper(), content[:300]))
    ui.shot("result-%s.png" % tool_id)
    if tool_id == "image-convert":
        # 结果态深色截图，供人工复核深色主题下的结果面板
        toggle = page.locator(".topbar-actions [data-theme-toggle]").first
        if toggle.count() > 0:
            toggle.click()
            page.wait_for_timeout(400)
            if page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "dark":
                ui.shot("result-image-convert-dark.png")
                toggle.click()
                page.wait_for_timeout(300)



# ------------------------------------------------------------------ 体验闭环
def _contrast_ratios(page):
    return page.evaluate(
        """() => {
          const parse = (value) => {
            const m = String(value).match(/rgba?\\(([^)]+)\\)/);
            if (!m) return null;
            const parts = m[1].split(",").map((x) => parseFloat(x));
            return { r: parts[0], g: parts[1], b: parts[2] };
          };
          const channel = (v) => {
            v /= 255;
            return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
          };
          const lum = (c) => 0.2126 * channel(c.r) + 0.7152 * channel(c.g) + 0.0722 * channel(c.b);
          const ratio = (a, b) => {
            const l1 = Math.max(lum(a), lum(b));
            const l2 = Math.min(lum(a), lum(b));
            return (l1 + 0.05) / (l2 + 0.05);
          };
          const host = document.createElement("div");
          host.style.position = "absolute";
          host.style.visibility = "hidden";
          document.body.appendChild(host);
          const sample = document.createElement("span");
          sample.style.color = "var(--ink-3)";
          sample.style.background = "var(--surface)";
          host.appendChild(sample);
          const ink3 = parse(getComputedStyle(sample).color);
          const surface = parse(getComputedStyle(sample).backgroundColor);
          sample.style.background = "var(--bg)";
          const bg = parse(getComputedStyle(sample).backgroundColor);
          const button = document.createElement("button");
          button.className = "btn btn-primary";
          button.type = "button";
          button.textContent = "contrast";
          host.appendChild(button);
          const buttonText = parse(getComputedStyle(button).color);
          const buttonBg = parse(getComputedStyle(button).backgroundColor);
          host.remove();
          return {
            ink3Surface: ratio(ink3, surface),
            ink3Bg: ratio(ink3, bg),
            buttonText: ratio(buttonText, buttonBg),
          };
        }"""
    )


def check_contrast(ui: UI):
    """P1-4：--ink-3 微标签与主按钮文字在浅/深两套主题下均达到 4.5:1。"""
    page = ui.page
    ui.goto("/", ".home")
    light = _contrast_ratios(page)
    page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    page.wait_for_timeout(250)
    dark = _contrast_ratios(page)
    page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    page.wait_for_timeout(200)
    problems = []
    for label, values in (("浅色", light), ("深色", dark)):
        for key, name in (
            ("ink3Surface", "--ink-3 对 surface"),
            ("ink3Bg", "--ink-3 对 bg"),
            ("buttonText", "主按钮文字对按钮底"),
        ):
            if values[key] < 4.5:
                problems.append("%s %s %.2f:1 < 4.5:1" % (label, name, values[key]))
    if problems:
        raise AssertionError("对比度不足：" + "；".join(problems))
    ui.shot("contrast-light.png")


def check_hash_guard(ui: UI):
    """P2-5：畸形 hash（decodeURIComponent 抛错）回退首页并给出中文提示。"""
    page = ui.page
    ui.goto("/", ".home")
    page.evaluate("() => { window.location.hash = '#/tool/%E0%A4%A'; }")
    page.wait_for_timeout(800)
    if not page.locator(".home").first.is_visible():
        raise AssertionError("畸形 hash 未回退首页（.home 不可见）")
    if not page.url.endswith("#/"):
        raise AssertionError("畸形 hash 未替换为 #/，url=%r" % page.url)
    toast_text = ""
    try:
        toast_text = page.locator(".toast").first.inner_text(timeout=2500)
    except Exception:  # noqa: BLE001
        pass
    if "链接" not in toast_text:
        raise AssertionError("畸形 hash 缺少中文提示 toast，实际=%r" % toast_text)
    ui.shot("hash-guard.png")


def check_image_batch(ui: UI):
    page = ui.page
    image = H.fixture("alpha.png").read_bytes()

    def switch_tool(tool):
        page.evaluate("(tool) => { location.hash = '#/tool/' + tool; }", tool)
        page.wait_for_selector(f'.tool-view[data-tool="{tool}"]')

    for tool, endpoint in (("image-convert", "convert"), ("image-resize", "resize")):
        ui.goto(f"/#/tool/{tool}", f'.tool-view[data-tool="{tool}"]')
        if endpoint == "convert":
            page.locator("#field-format").select_option("png")
        requests = []
        names = ["first.png", "retry-one.png", "retry-two.png", "last.png"]
        path = f"**/api/image/{endpoint}"

        def fail_first_attempt(route):
            body = route.request.post_data_buffer or b""
            uploads = re.findall(rb'filename="([^"]+)"', body)
            requests.append(uploads)
            if len(uploads) == 1 and uploads[0].startswith(b"retry-") and requests.count(uploads) == 1:
                route.fulfill(
                    status=422, content_type="application/json",
                    body=json.dumps({"ok": False, "error": "请重试这张图片", "code": "test_retry"}),
                )
            else:
                route.continue_()

        page.route(path, fail_first_attempt)
        try:
            selected = [names[1], names[0], *names[2:]]
            page.locator("#primary-file-input").set_input_files([
                {"name": name, "mimeType": "image/png", "buffer": image} for name in selected
            ])
            assert page.locator(".file-queue-name").all_text_contents() == selected
            row = page.locator(".file-queue-item").nth(1)
            page.locator("[data-dropzone]").focus()
            for _ in range(3):
                page.keyboard.press("Tab")
            expect(row.locator('[data-move="up"]')).to_be_focused()
            page.keyboard.press("Space")
            assert page.locator(".file-queue-name").all_text_contents() == names
            expect(page.locator('.file-queue-item').first.locator('[data-move="down"]')).to_be_focused()
            assert page.locator('.file-queue-item').first.locator('[data-move="up"]').is_disabled()
            switch_tool("qrcode")
            switch_tool(tool)
            assert page.locator(".file-queue-name").all_text_contents() == names
            page.locator("[data-run]").click()
            page.wait_for_selector(".file-queue-item.has-error", timeout=15000)
            assert requests == [[name.encode()] for name in names]
            assert page.locator(".file-queue-name").all_text_contents() == names[1:3]
            assert page.locator(".file-queue-error").all_text_contents() == ["请重试这张图片"] * 2
            assert page.locator(".result-card .file-row-name").all_text_contents() == [names[0], names[3]]
            assert page.locator(".result-card .result-preview").count() == 0
            switch_tool("qrcode")
            switch_tool(tool)
            assert page.locator(".file-queue-error").all_text_contents() == ["请重试这张图片"] * 2
            assert page.locator(".result-card .file-row-name").all_text_contents() == [names[0], names[3]]
            with page.expect_download(timeout=15000) as archive:
                page.get_by_role("button", name="下载 ZIP", exact=True).click()
            with ZipFile(archive.value.path()) as saved:
                assert saved.namelist() == [names[0], names[3]]
                assert all(saved.read(name).startswith(b"\x89PNG\r\n\x1a\n") for name in saved.namelist())

            for index, name in enumerate(names[1:3], start=1):
                page.get_by_role("button", name=f"重试 {name}", exact=True).click()
                page.wait_for_function(
                    "(total) => document.querySelectorAll('.result-card .file-row').length === total",
                    arg=2 + index, timeout=15000,
                )
                assert requests[-1] == [name.encode()]
            assert len(requests) == 6
            assert page.locator(".file-queue-item").count() == 0
            assert page.locator("[data-run]").is_disabled()
            assert page.locator(".result-card .file-row-name").all_text_contents() == [
                names[0], names[3], names[1], names[2],
            ]
            for link in page.locator(".result-card .result-files a[download]").all():
                file_response = page.request.get(ui.base + link.get_attribute("href"))
                assert file_response.ok and file_response.body().startswith(b"\x89PNG\r\n\x1a\n")
        finally:
            page.unroute(path, fail_first_attempt)

    names = ["finished.png", "waiting.png", "not-started.png"]
    requests = []
    path = "**/api/image/resize"

    pending = []

    def stall_after_first(route):
        body = route.request.post_data_buffer or b""
        requests.extend(re.findall(rb'filename="([^"]+)"', body))
        if len(requests) == 1:
            route.continue_()
        else:
            pending.append(route)

    page.route(path, stall_after_first)
    try:
        page.locator("#primary-file-input").set_input_files([
            {"name": name, "mimeType": "image/png", "buffer": image} for name in names
        ])
        with page.expect_request(
            lambda request: request.url.endswith("/api/image/resize")
            and b'filename="waiting.png"' in (request.post_data_buffer or b""),
            timeout=15000,
        ):
            page.locator("[data-run]").click()
        page.locator("[data-cancel]").click()
        page.wait_for_selector(".result-card .file-row-name", timeout=15000)
        assert requests == [b"finished.png", b"waiting.png"]
        assert page.locator(".result-card .file-row-name").all_text_contents() == [names[0]]
        assert page.locator(".file-queue-name").all_text_contents() == names[1:]
        assert "服务器可能仍在处理" in page.locator("[data-status]").inner_text()
        switch_tool("qrcode")
        switch_tool("image-resize")
        assert page.locator(".file-queue-name").all_text_contents() == names[1:]
        with page.expect_request(
            lambda request: request.url.endswith("/api/image/resize")
            and b'filename="waiting.png"' in (request.post_data_buffer or b""),
            timeout=15000,
        ):
            page.locator("[data-run]").click()
        switch_tool("qrcode")
        switch_tool("image-resize")
        assert page.locator(".file-queue-name").all_text_contents() == names[1:]
        assert page.locator(".result-card .file-row-name").all_text_contents() == [names[0]]
        assert "队列已暂停" in page.locator("[data-status]").inner_text()
        page.get_by_role("button", name="再次使用", exact=True).click()
        switch_tool("qrcode")
        switch_tool("image-resize")
        assert page.locator(".file-queue-item").count() == 0
    finally:
        abort_pending(pending)
        page.unroute(path, stall_after_first)


def check_image_queue_touch_order(ui: UI):
    browser = ui.page.context.browser
    context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    try:
        page = context.new_page()
        page.goto(ui.base + "/#/tool/image-resize")
        page.wait_for_selector('.tool-view[data-tool="image-resize"]')
        image = H.fixture("alpha.png").read_bytes()
        page.locator("#primary-file-input").set_input_files([
            {"name": name, "mimeType": "image/png", "buffer": image}
            for name in ("one.png", "two.png", "three.png")
        ])
        first = page.locator(".file-queue-item").first.locator('[data-move="down"]')
        size = first.evaluate("(button) => [button.offsetWidth, button.offsetHeight]")
        assert min(size) >= 44, size
        first.tap()
        assert page.locator(".file-queue-name").all_text_contents() == ["two.png", "one.png", "three.png"]
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    finally:
        context.close()


def check_overlay_a11y(ui: UI):
    """检查历史抽屉的焦点管理和命令面板的可访问结构。"""
    page = ui.page
    ui.goto("/", ".home")
    drawer = page.locator("#historyDrawer")
    assert drawer.get_attribute("inert") is not None
    page.locator("#historyBtn").click()
    page.wait_for_selector("#historyDrawer.is-open", timeout=5000)
    assert drawer.get_attribute("aria-hidden") == "false"
    page.wait_for_function(
        "() => document.getElementById('historyDrawer').contains(document.activeElement)",
        timeout=5000,
    )
    ui.shot("history-a11y.png", full_page=False)
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.getElementById('historyDrawer').hasAttribute('inert')")

    page.keyboard.press("Control+k")
    page.wait_for_selector(".palette.visible, .palette.is-open", timeout=5000)
    page.wait_for_timeout(400)
    palette = page.evaluate(
        """() => {
          const list = document.getElementById('paletteList');
          const input = document.getElementById('paletteInput');
          const active = list ? list.querySelector('.palette-item.is-active') : null;
          const groups = list ? list.querySelectorAll('.palette-group-label') : [];
          return {
            role: list ? list.getAttribute('role') : null,
            inputControls: input ? input.getAttribute('aria-controls') : null,
            activeDescendant: input ? input.getAttribute('aria-activedescendant') : null,
            activeId: active ? active.id : null,
            activeSelected: active ? active.getAttribute('aria-selected') : null,
            groupRoles: Array.from(groups).map((el) => el.getAttribute('role')),
          };
        }"""
    )
    if palette["role"] != "listbox":
        raise AssertionError("命令面板列表 role 应为 listbox：%r" % palette)
    if palette["inputControls"] != "paletteList":
        raise AssertionError("命令面板输入 aria-controls 缺失：%r" % palette)
    if not palette["activeDescendant"] or palette["activeDescendant"] != palette["activeId"]:
        raise AssertionError("aria-activedescendant 未指向当前选项：%r" % palette)
    if palette["activeSelected"] != "true":
        raise AssertionError("当前选项缺少 aria-selected=true：%r" % palette)
    if any(role != "presentation" for role in palette["groupRoles"]):
        raise AssertionError("分组标签 role 应为 presentation：%r" % palette)
    ui.shot("palette-a11y.png", full_page=False)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)

    ui.goto("/#/tool/markdown", '.tool-view[data-tool="markdown"]')
    names = page.evaluate(
        """() => Array.from(document.querySelectorAll('.tool-view textarea'))
          .map((el) => ({
            labelled: Boolean(el.labels && el.labels.length),
            aria: el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || '',
          }))"""
    )
    if any((not item["labelled"]) and not item["aria"] for item in names):
        raise AssertionError("工具页 textarea 缺少可访问名称：%r" % names)


def check_mobile_drawer(ui: UI):
    """P1-2 / P1-4：移动端侧栏关闭态不可聚焦、打开后焦点移入、Esc 关闭并还原，
    触控目标 ≥ 44px。"""
    page = ui.page
    page.set_viewport_size({"width": 390, "height": 844})
    try:
        ui.goto("/", ".home")
        closed = page.evaluate(
            """() => {
              const sidebar = document.getElementById('sidebar');
              const toggle = document.getElementById('navToggle');
              return {
                inert: sidebar.hasAttribute('inert') || sidebar.inert === true,
                hidden: sidebar.getAttribute('aria-hidden'),
                expanded: toggle ? toggle.getAttribute('aria-expanded') : null,
              };
            }"""
        )
        if not closed["inert"]:
            raise AssertionError("移动端关闭态侧栏未 inert（可 Tab 聚焦）：%r" % closed)
        if closed["hidden"] != "true":
            raise AssertionError("移动端关闭态侧栏 aria-hidden 应为 true：%r" % closed)
        if closed["expanded"] != "false":
            raise AssertionError("navToggle aria-expanded 应为 false：%r" % closed)
        ui.shot("home-mobile-nav-closed.png")
        page.click("#navToggle")
        page.wait_for_selector("#sidebar.is-open", state="visible", timeout=5000)
        page.wait_for_timeout(400)
        opened = page.evaluate(
            """() => {
              const sidebar = document.getElementById('sidebar');
              const toggle = document.getElementById('navToggle');
              return {
                inert: sidebar.hasAttribute('inert') || sidebar.inert === true,
                hidden: sidebar.getAttribute('aria-hidden'),
                expanded: toggle ? toggle.getAttribute('aria-expanded') : null,
                focusInside: sidebar.contains(document.activeElement),
              };
            }"""
        )
        if opened["inert"]:
            raise AssertionError("打开侧栏后仍为 inert")
        if opened["hidden"] != "false":
            raise AssertionError("打开侧栏后 aria-hidden 应为 false：%r" % opened)
        if opened["expanded"] != "true":
            raise AssertionError("打开侧栏后 aria-expanded 应为 true：%r" % opened)
        if not opened["focusInside"]:
            raise AssertionError("打开侧栏后焦点未移入侧栏")
        ui.shot("mobile-nav-open.png", full_page=False)
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        after = page.evaluate(
            """() => {
              const sidebar = document.getElementById('sidebar');
              return {
                inert: sidebar.hasAttribute('inert') || sidebar.inert === true,
                hidden: sidebar.getAttribute('aria-hidden'),
                focusOutside: !sidebar.contains(document.activeElement),
              };
            }"""
        )
        if not after["inert"] or after["hidden"] != "true":
            raise AssertionError("关闭侧栏后未恢复 inert/aria-hidden：%r" % after)
        if not after["focusOutside"]:
            raise AssertionError("关闭侧栏后焦点仍在侧栏内")
        targets = page.evaluate(
            """() => {
              const selectors = ['#navToggle', '[data-theme-toggle]', '#historyBtn'];
              const result = [];
              selectors.forEach((selector) => {
                const el = document.querySelector(selector);
                if (!el) return;
                const style = getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return;
                const box = el.getBoundingClientRect();
                result.push({ selector, width: box.width, height: box.height });
              });
              return result;
            }"""
        )
        for item in targets:
            if item["width"] < 44 or item["height"] < 44:
                raise AssertionError(
                    "移动端触控目标 %s 小于 44px：%r" % (item["selector"], item)
                )
        ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
        run_box = page.evaluate(
            """() => {
              const el = document.querySelector('.tool-view [data-run], .tool-view .btn-primary');
              if (!el) return null;
              const box = el.getBoundingClientRect();
              return { width: box.width, height: box.height };
            }"""
        )
        if run_box and run_box["height"] < 44:
            raise AssertionError("移动端主运行按钮高度 %.1f < 44px" % run_box["height"])
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})


def check_param_memory(ui: UI):
    """P2-13：参数按工具记忆（localStorage），刷新后恢复。"""
    page = ui.page
    ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
    page.locator('.tool-view select').first.select_option("jpg")
    page.wait_for_timeout(300)
    stored = page.evaluate("() => localStorage.getItem('toolbox.params.image-convert')")
    if not stored or '"format"' not in stored or '"jpg"' not in stored:
        raise AssertionError("参数未写入 localStorage：%r" % stored)
    slider = page.locator('.tool-view input[type="range"]').first
    if slider.count():
        slider.evaluate(
            "(el) => { el.value = '60'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
        )
        page.wait_for_timeout(300)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector('.tool-view[data-tool="image-convert"]', state="visible", timeout=20000)
    page.wait_for_timeout(500)
    value = page.locator('.tool-view select').first.input_value()
    if value != "jpg":
        raise AssertionError("刷新后 select 参数未恢复为 jpg，实际=%r" % value)
    if slider.count():
        range_value = page.locator('.tool-view input[type="range"]').first.input_value()
        if range_value != "60":
            raise AssertionError("刷新后 range 参数未恢复为 60，实际=%r" % range_value)
    ui.shot("param-memory.png")
    page.evaluate("() => localStorage.removeItem('toolbox.params.image-convert')")


def check_ctrl_enter(ui: UI):
    """P2-13：Ctrl/⌘+Enter 直接运行当前工具。"""
    page = ui.page
    ui.goto("/#/tool/qrcode", '.tool-view[data-tool="qrcode"]')
    textarea = page.locator(".tool-view textarea").first
    if textarea.count() == 0:
        raise AssertionError("二维码工具缺少 textarea 输入")
    textarea.fill("https://example.com/ctrl-enter")
    page.wait_for_timeout(250)
    textarea.press("Control+Enter")
    try:
        page.wait_for_selector(".result-card", state="visible", timeout=60000)
    except PWTimeoutError:
        raise AssertionError("Ctrl+Enter 未触发运行（60s 内无 .result-card）")
    card_class = page.locator(".result-card").first.get_attribute("class") or ""
    if "is-error" in card_class:
        raise AssertionError("Ctrl+Enter 运行结果落入错误态")
    ui.shot("result-ctrl-enter.png")


def check_sanitize(ui: UI):
    """P2-8：markdown HTML 清洗模块（禁 script/事件属性/javascript: URL）。"""
    page = ui.page
    ui.goto("/", ".home")
    cleaned = page.evaluate(
        """async () => {
          const mod = await import('/static/js/sanitize.js');
          const payload = '<p onclick="alert(1)">ok</p>'
            + '<script>window.__xss = 1<\\/script>'
            + '<img src="x" onerror="window.__xss = 2">'
            + '<a href="javascript:alert(1)">bad</a>'
            + '<iframe src="https://evil.test"></iframe>';
          return mod.sanitizeHtml(payload);
        }"""
    )
    lowered = cleaned.lower()
    for needle in ("<script", "onclick", "onerror", "javascript:", "<iframe", "evil.test"):
        if needle in lowered:
            raise AssertionError("sanitizeHtml 未清理 %r，输出=%r" % (needle, cleaned))
    if "ok" not in cleaned:
        raise AssertionError("sanitizeHtml 误删安全内容：%r" % cleaned)
    if page.evaluate("() => window.__xss || 0"):
        raise AssertionError("XSS payload 被执行")


def check_confirm_dialog(ui: UI):
    """P2-9 / P2-10：清空历史前弹确认弹窗（alertdialog、焦点圈定、Esc 关闭）。"""
    page = ui.page
    ui.goto("/", ".home")
    page.click("#historyBtn")
    page.wait_for_selector("#historyDrawer.is-open", state="visible", timeout=5000)
    page.wait_for_timeout(500)
    clear_btn = page.locator("#historyClear")
    if clear_btn.is_disabled():
        raise AssertionError("历史非空但清空按钮为 disabled")
    clear_btn.click()
    page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
    page.wait_for_timeout(300)
    dialog = page.evaluate(
        """() => {
          const layer = document.querySelector('.confirm-layer');
          return {
            role: layer.getAttribute('role'),
            modal: layer.getAttribute('aria-modal'),
            labelled: Boolean(layer.getAttribute('aria-labelledby')),
            described: Boolean(layer.getAttribute('aria-describedby')),
            focusInside: layer.contains(document.activeElement),
            danger: Boolean(layer.querySelector('.btn-danger')),
          };
        }"""
    )
    if dialog["role"] != "alertdialog":
        raise AssertionError("确认弹窗 role 应为 alertdialog：%r" % dialog)
    if dialog["modal"] != "true":
        raise AssertionError("确认弹窗缺少 aria-modal=true：%r" % dialog)
    if not dialog["labelled"] or not dialog["described"]:
        raise AssertionError("确认弹窗缺少 aria-labelledby/aria-describedby：%r" % dialog)
    if not dialog["focusInside"]:
        raise AssertionError("确认弹窗打开后焦点未移入")
    if not dialog["danger"]:
        raise AssertionError("清空历史为危险操作，确认按钮应为红色 .btn-danger")
    ui.shot("confirm-dialog.png", full_page=False)
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    if page.locator(".confirm-layer").count():
        raise AssertionError("Esc 未关闭确认弹窗")
    if not page.locator("#historyDrawer.is-open").count():
        raise AssertionError("关闭确认弹窗时历史抽屉被一并关闭")
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)


def check_cancel(ui: UI):
    """P1-3：长任务可取消（请求悬挂），取消后回到可操作状态并给出中文说明。"""
    page = ui.page
    ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
    file_input = page.locator('.tool-view input[type="file"]').first
    if file_input.count() == 0:
        raise AssertionError("图片工具缺少文件输入")
    file_input.set_input_files(str(H.fixture("sample.png")))
    page.wait_for_timeout(400)

    pending = []

    def stall(route):
        pending.append(route)

    page.route("**/api/image/convert", stall)
    try:
        run = page.locator('.tool-view [data-run], .tool-view .btn-primary').first
        if run.is_disabled():
            raise AssertionError("选择文件后主按钮仍为 disabled")
        run.click()
        try:
            page.wait_for_selector(".run-cancel:visible", timeout=8000)
        except PWTimeoutError:
            raise AssertionError("运行中未显示取消按钮 .run-cancel")
        page.locator(".run-cancel").first.click()
        try:
            page.wait_for_selector(".result-card.is-cancelled", state="visible", timeout=10000)
        except PWTimeoutError:
            text = ""
            try:
                text = page.locator(".tool-view").inner_text(timeout=1500)[:400]
            except Exception:  # noqa: BLE001
                pass
            raise AssertionError("取消后未渲染 .result-card.is-cancelled：%r" % text)
        cancelled_text = page.locator(".result-card.is-cancelled").first.inner_text()
        if "已取消" not in cancelled_text:
            raise AssertionError("取消结果卡缺少「已取消」文案：%r" % cancelled_text)
        status = ""
        try:
            status = page.locator(".status-line").first.inner_text(timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        if "服务器可能仍在处理" not in status:
            raise AssertionError("取消后状态行未说明服务端仍可能处理：%r" % status)
        try:
            page.wait_for_function(
                "() => { const btn = document.querySelector('.tool-view [data-run]');"
                " return btn && !btn.disabled; }",
                timeout=6000,
            )
        except PWTimeoutError:
            raise AssertionError("取消后主按钮未恢复可用（无法立即重试）")
        if page.locator(".run-cancel").first.is_visible():
            raise AssertionError("取消完成后取消按钮仍然可见")
        if "sample.png" not in page.locator(".tool-view").inner_text():
            raise AssertionError("取消后输入文件被清空（用户无法直接重试）")
        ui.shot("result-cancelled.png")
    finally:
        abort_pending(pending)
        page.unroute("**/api/image/convert", stall)


# ------------------------------------------------------------------ WP4 存储管理
def _open_storage_via_sidebar(ui: UI):
    page = ui.page
    page.click("#sidebar [data-storage-open]")
    try:
        page.wait_for_selector(".storage-layer.is-open", state="visible", timeout=8000)
    except PWTimeoutError:
        raise AssertionError("点击侧栏「存储」未打开存储管理面板（.storage-layer.is-open）")
    try:
        page.wait_for_selector(".storage-panel .storage-stat", state="visible", timeout=8000)
    except PWTimeoutError:
        text = ""
        try:
            text = page.locator(".storage-panel").inner_text(timeout=1500)[:400]
        except Exception:  # noqa: BLE001
            pass
        raise AssertionError("存储面板未渲染统计卡（/api/storage 可能不可用）：%r" % text)


def check_storage_panel(ui: UI):
    """WP4：侧栏 / 命令面板入口 → 存储统计 + 分类明细 + 清理入口。"""
    page = ui.page
    ui.goto("/", ".home")
    _open_storage_via_sidebar(ui)

    stats = page.locator(".storage-layer .storage-stat")
    if stats.count() != 4:
        raise AssertionError("存储统计卡数量 %d != 4" % stats.count())
    labels = page.locator(".storage-layer .storage-stat-label").all_inner_texts()
    for expect in ("输出文件", "占用空间", "历史记录", "临时上传"):
        if not any(expect in label for label in labels):
            raise AssertionError("存储统计缺少「%s」：%r" % (expect, labels))

    categories = page.locator(".storage-layer .storage-category")
    if categories.count() < 4:
        raise AssertionError(
            "输出分类行数量 %d < 4：%r" % (categories.count(), categories.all_inner_texts())
        )
    if not page.locator(".storage-layer .storage-category .btn:not([disabled])").count():
        raise AssertionError("所有分类清理按钮均为 disabled（前面真实流程应已产生输出文件）")
    actions = page.locator(".storage-layer .storage-actions .btn")
    if actions.count() != 4:
        raise AssertionError("存储清理入口数量 %d != 4" % actions.count())
    role = page.locator(".storage-layer").first.get_attribute("role")
    if role != "dialog":
        raise AssertionError("存储面板 role 应为 dialog：%r" % role)
    title = page.locator(".storage-layer .storage-title").inner_text()
    if "存储管理" not in title:
        raise AssertionError("存储面板标题缺少「存储管理」：%r" % title)
    ui.shot("storage-light.png", full_page=False)

    page.keyboard.press("Escape")
    try:
        page.wait_for_selector(".storage-layer.is-open", state="detached", timeout=5000)
    except PWTimeoutError:
        raise AssertionError("Esc 未能关闭存储面板")
    if page.evaluate("() => document.getElementById('sidebar').hasAttribute('inert')"):
        raise AssertionError("关闭存储面板后侧栏仍为 inert")
    focus_on_trigger = page.evaluate(
        "() => { const el = document.activeElement;"
        " return Boolean(el && el.getAttribute('data-storage-open') !== null); }"
    )
    if not focus_on_trigger:
        raise AssertionError("Esc 关闭存储面板后焦点未归还到入口按钮")

    # 命令面板入口：搜索「存储」并回车
    page.keyboard.press("Control+k")
    page.wait_for_selector("#paletteInput", state="visible", timeout=5000)
    page.fill("#paletteInput", "存储")
    page.wait_for_timeout(350)
    first_name = ""
    try:
        first_name = page.locator(".palette-item .palette-item-name").first.inner_text(timeout=2000)
    except Exception:  # noqa: BLE001
        pass
    if "存储管理" not in first_name:
        raise AssertionError("命令面板搜索「存储」首项不是存储管理：%r" % first_name)
    page.keyboard.press("Enter")
    try:
        page.wait_for_selector(".storage-layer.is-open", state="visible", timeout=8000)
    except PWTimeoutError:
        raise AssertionError("命令面板回车未打开存储面板")
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)


def check_storage_actions(ui: UI):
    """WP4：分类清理与「全部清理」都走 confirmDialog（Esc 取消不执行）。"""
    page = ui.page
    ui.goto("/", ".home")
    _open_storage_via_sidebar(ui)
    try:
        page.locator(".storage-layer .storage-category .btn:not([disabled])").first.click()
        page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
        dialog_text = page.locator(".confirm-dialog").first.inner_text()
        if "清理" not in dialog_text:
            raise AssertionError("分类清理确认弹窗文案缺少「清理」：%r" % dialog_text)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        if page.locator(".confirm-layer.is-open").count():
            raise AssertionError("Esc 未关闭分类清理确认弹窗")
        if not page.locator(".storage-layer.is-open").count():
            raise AssertionError("取消清理后存储面板被一并关闭")

        page.locator(".storage-layer .storage-actions .btn-danger").first.click()
        page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
        if not page.locator(".confirm-layer .confirm-actions .btn-danger").count():
            raise AssertionError("危险清理确认弹窗缺少 .btn-danger 危险按钮")
        ui.shot("storage-confirm.png", full_page=False)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

        if not ui.isolated:
            return
        # 仅隔离服务上提交清理。
        page.get_by_role("button", name="清理临时上传").click()
        page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
        page.locator(".confirm-layer .confirm-actions .btn-primary").first.click()
        try:
            page.wait_for_function(
                "() => { const t = document.querySelector('.toasts');"
                " return Boolean(t && /已清理/.test(t.innerText)); }",
                timeout=8000,
            )
        except PWTimeoutError:
            raise AssertionError("清理临时上传后缺少「已清理」toast")
        try:
            page.wait_for_function(
                "() => { const n = document.querySelector('.storage-layer .storage-notes');"
                " return Boolean(n && /临时上传 0 个/.test(n.innerText)); }",
                timeout=8000,
            )
        except PWTimeoutError:
            raise AssertionError("清理临时上传后存储面板未刷新")
        ui.shot("storage-clean-uploads.png", full_page=False)
    finally:
        for _ in range(3):
            if not page.locator(".confirm-layer.is-open").count():
                break
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        for _ in range(3):
            if not page.locator(".storage-layer.is-open").count():
                break
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)


def check_output_cache_after_delete(ui: UI):
    if not ui.isolated:
        raise H.SkipTest("仅在隔离服务清理测试输出")
    page = ui.page
    ui.goto("/#/tool/image-resize", '.tool-view[data-tool="image-resize"]')
    sample = H.fixture("alpha.png").read_bytes()
    page.locator("#primary-file-input").set_input_files([
        {"name": name, "mimeType": "image/png", "buffer": sample}
        for name in ("delete-first.png", "delete-later.png")
    ])
    page.locator("[data-run]").click()
    page.wait_for_function("() => document.querySelectorAll('.result-card .file-row').length === 2")
    rows = page.locator(".result-card .file-row")
    urls = [row.locator("a[download]").get_attribute("href") for row in rows.all()]
    rows.first.locator(".file-row-delete").click()
    with page.expect_response(lambda response: response.request.method == "DELETE" and response.ok):
        page.locator(".confirm-layer .btn-danger").click()
    page.wait_for_function("() => document.querySelectorAll('.result-card .file-row').length === 1")
    assert rows.locator("a[download]").get_attribute("href") == urls[1]

    page.evaluate("location.hash = '#/tool/qrcode'")
    page.wait_for_selector('.tool-view[data-tool="qrcode"]')
    _open_storage_via_sidebar(ui)
    page.get_by_role("button", name="清理全部输出", exact=True).click()
    with page.expect_response(lambda response: response.url.endswith("/api/storage/clean") and response.ok):
        page.get_by_role("button", name="全部清理", exact=True).click()
    page.keyboard.press("Escape")
    page.evaluate("location.hash = '#/tool/image-resize'")
    page.wait_for_selector('.tool-view[data-tool="image-resize"]')
    assert rows.count() == 0
    for url in urls:
        assert page.request.get(ui.base + url).status == 404
    page.locator("#historyBtn").click()
    page.wait_for_selector("#historyDrawer .history-list")
    assert page.locator("#historyDrawer a[download]").count() == 0
    page.keyboard.press("Escape")

    held = []

    def delay_result(route):
        response = H.http(
            "POST", "/api/image/resize", base=ui.base, fields={"percent": "50"},
            files=[H.file_part("file", H.fixture("alpha.png"))],
        )
        held.append((route, response))

    page.route("**/api/image/resize", delay_result)
    try:
        page.locator("#primary-file-input").set_input_files(str(H.fixture("alpha.png")))
        page.locator("[data-run]").click()
        deadline = time.monotonic() + 10
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert len(held) == 1 and held[0][1].status == 200

        _open_storage_via_sidebar(ui)
        page.get_by_role("button", name="清理全部输出", exact=True).click()
        with page.expect_response(lambda response: response.url.endswith("/api/storage") and response.ok):
            with page.expect_response(lambda response: response.url.endswith("/api/storage/clean") and response.ok):
                page.get_by_role("button", name="全部清理", exact=True).click()
        page.keyboard.press("Escape")
        route, response = held.pop()
        route.fulfill(status=response.status, content_type="application/json", body=response.body)
        page.wait_for_selector(".result-busy", state="hidden")
        assert rows.count() == 0
    finally:
        if held:
            held[0][0].abort()
        page.unroute("**/api/image/resize", delay_result)


def check_storage_dark(ui: UI):
    """WP4：存储面板深色主题截图（全部颜色走令牌）。"""
    page = ui.page
    ui.goto("/", ".home")
    page.evaluate("() => localStorage.setItem('toolbox.theme', 'dark')")
    try:
        ui.goto("/", ".home")
        theme = page.evaluate("() => document.documentElement.dataset.theme")
        if theme != "dark":
            raise AssertionError("设置深色主题后 data-theme=%r" % theme)
        _open_storage_via_sidebar(ui)
        ui.shot("storage-dark.png", full_page=False)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    finally:
        page.evaluate("() => localStorage.removeItem('toolbox.theme')")
        ui.goto("/", ".home")


def check_storage_mobile(ui: UI):
    """WP4：历史抽屉 footer 入口 → 移动端面板不溢出、触控目标 ≥ 44px、Esc 还原焦点。"""
    page = ui.page
    page.set_viewport_size({"width": 390, "height": 844})
    try:
        ui.goto("/", ".home")
        page.click("#historyBtn")
        page.wait_for_selector("#historyDrawer.is-open", state="visible", timeout=5000)
        page.wait_for_timeout(400)
        trigger = page.locator("#historyDrawer .drawer-foot-actions [data-storage-open]").first
        if not trigger.count():
            raise AssertionError("历史抽屉 footer 缺少「管理存储」入口")
        trigger.click()
        page.wait_for_selector(".storage-layer.is-open", state="visible", timeout=8000)
        page.wait_for_selector(".storage-panel .storage-stat", state="visible", timeout=8000)
        overflow, scroll_width, client_width = ui.overflow()
        if overflow:
            raise AssertionError(
                "移动端存储面板横向溢出：scrollWidth=%d clientWidth=%d"
                % (scroll_width, client_width)
            )
        box = page.locator(".storage-panel").first.bounding_box()
        if box and (box["x"] < -1 or box["x"] + box["width"] > 390 + 1):
            raise AssertionError("移动端存储面板超出视口：%r" % box)
        heights = page.evaluate(
            "() => Array.from(document.querySelectorAll('.storage-layer .storage-actions .btn'))"
            ".filter((el) => el.offsetParent !== null)"
            ".map((el) => Math.round(el.getBoundingClientRect().height))"
        )
        if not heights or min(heights) < 44:
            raise AssertionError("移动端存储操作按钮高度 < 44px：%r" % heights)
        ui.shot("storage-mobile.png", full_page=False)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        if page.locator(".storage-layer.is-open").count():
            raise AssertionError("Esc 未关闭移动端存储面板")
        focus_in_drawer = page.evaluate(
            "() => { const drawer = document.getElementById('historyDrawer');"
            " return Boolean(drawer && document.activeElement && drawer.contains(document.activeElement)); }"
        )
        if not focus_in_drawer:
            raise AssertionError("关闭存储面板后焦点未回到仍打开的历史抽屉内")
        if not page.locator("#historyDrawer.is-open").count():
            raise AssertionError("从抽屉打开存储面板后，关闭时历史抽屉被一并关闭")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})


def check_subtitle_flow(ui: UI):
    page = ui.page
    ui.goto("/#/tool/subtitle-convert", '.tool-view[data-tool="subtitle-convert"]')
    subtitle = (
        "[Events]\nFormat: Start, End, Text\n"
        "Dialogue: 0:00:00.50,0:00:02.00,字幕预览\n"
    )
    picker = page.locator('.tool-view input[type="file"]').first
    queue = page.locator(".tool-view .file-queue-name")
    run = page.locator(".tool-view [data-run]")
    picker.set_input_files({"name": "单个字幕.ass", "mimeType": "text/plain", "buffer": subtitle.encode("utf-8")})
    run.click()
    expect(page.locator(".result-title")).to_have_text("单个字幕.srt")
    expect(queue).to_have_count(0)
    expect(run).to_be_disabled()

    original_name = "你好 [简体] & 01"
    picker.set_input_files([
        {"name": original_name + ".ass", "mimeType": "text/plain", "buffer": b"bad subtitle"},
        {"name": original_name + ".ass", "mimeType": "text/plain", "buffer": subtitle.encode("utf-8")},
        {"name": "旧版.ssa", "mimeType": "text/plain", "buffer": subtitle.replace("字幕预览", "第二个").encode("utf-16")},
    ])
    run.click()
    previews = page.locator(".result-card .result-file-preview")
    expect(previews).to_have_count(2)
    expect(queue).to_have_text([original_name + ".ass"])
    expect(run).to_be_enabled()
    expect(page.locator(".result-card .result-file-preview[open]")).to_have_count(0)
    expect(previews.first.locator("pre")).to_be_hidden()
    previews.first.locator("summary").click()
    expect(previews.first.locator("pre")).to_be_visible()
    assert "字幕预览" in previews.first.locator("pre").inner_text()
    assert previews.first.locator("summary").inner_text() == "字幕预览 · " + original_name + ".srt"
    previews.nth(1).locator("summary").click()
    assert "第二个" in previews.nth(1).locator("pre").inner_text()
    assert original_name + ".ass" in page.locator(".result-warnings").inner_text()
    assert page.locator(".result-files .file-row-name").all_text_contents() == [
        original_name + ".srt", "旧版.srt"
    ]
    with page.expect_download() as received:
        page.locator(".result-file-with-preview a[download]").first.click()
    download = received.value
    assert download.suggested_filename == original_name + ".srt"
    assert "00:00:00,500 --> 00:00:02,000" in download.path().read_text(encoding="utf-8-sig")
    ui.shot("result-subtitle-convert.png")

    page.locator(".result-file-with-preview").first.get_by_role("button", name="用于字幕烧录").click()
    page.wait_for_selector('.tool-view[data-tool="burn-subtitles"]')
    slot = page.locator('[data-file-slot="srt"]')
    assert "已有字幕" in slot.inner_text() and original_name + ".srt" in slot.inner_text()
    assert not page.locator("#field-srt").evaluate("(input) => input.files.length")
    video = page.locator('.tool-view input[type="file"]').first
    video.set_input_files({"name": "sample.mp4", "mimeType": "video/mp4", "buffer": b"sample"})
    page.locator("#historyBtn").click()
    record = page.locator("#historyDrawer .history-item").filter(has_text=original_name + ".srt").first
    for name, text in [(original_name + ".srt", "字幕预览"), ("旧版.srt", "第二个")]:
        with page.expect_download() as received:
            record.get_by_role("link", name="下载 " + name, exact=True).click()
        assert received.value.suggested_filename == name
        assert text in received.value.path().read_text(encoding="utf-8-sig")
    alternative = page.locator(".history-file-row").filter(has_text="旧版")
    alternative.get_by_role("button", name="用于字幕烧录").first.click()
    assert "旧版" in slot.inner_text(), "从历史记录更换字幕失败"
    assert page.locator(".dropzone .file-chip-name").inner_text() == "sample.mp4", "更换字幕时视频被清空"
    assert page.locator(".tool-view [data-run]").is_enabled()
    ui.shot("subtitle-burn-handoff.png")


def check_history_file_delete(ui: UI):
    """WP4：历史抽屉里每个输出文件可单独删除（confirmDialog + 列表刷新）。"""
    page = ui.page
    ui.goto("/", ".home")
    page.click("#historyBtn")
    page.wait_for_selector("#historyDrawer.is-open", state="visible", timeout=5000)
    try:
        page.wait_for_selector("#historyDrawer .history-file-delete", state="visible", timeout=8000)
    except PWTimeoutError:
        raise AssertionError("历史抽屉条目缺少单文件删除按钮 .history-file-delete")
    rows_before = page.locator("#historyDrawer .history-file-row").count()
    page.locator("#historyDrawer .history-file-delete").first.click()
    page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
    dialog_text = page.locator(".confirm-dialog").first.inner_text()
    if "删除" not in dialog_text:
        raise AssertionError("单文件删除确认弹窗文案缺少「删除」：%r" % dialog_text)
    ui.shot("history-file-delete.png", full_page=False)

    # 先取消：文件与列表都不应变化
    page.locator(".confirm-layer .confirm-actions .btn-secondary").first.click()
    page.wait_for_timeout(500)
    if page.locator(".confirm-layer.is-open").count():
        raise AssertionError("取消后确认弹窗未关闭")
    if page.locator("#historyDrawer .history-file-row").count() != rows_before:
        raise AssertionError("取消删除后历史文件行数量发生变化")

    if not ui.isolated:
        return
    # 再确认删除
    page.locator("#historyDrawer .history-file-delete").first.click()
    page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
    page.locator(".confirm-layer .confirm-actions .btn-danger").first.click()
    try:
        page.wait_for_function(
            "(before) => document.querySelectorAll('#historyDrawer .history-file-row').length < before",
            arg=rows_before,
            timeout=8000,
        )
    except PWTimeoutError:
        raise AssertionError("确认删除后历史文件行数量未减少（before=%d）" % rows_before)
    if page.locator(".confirm-layer.is-open").count():
        raise AssertionError("删除完成后确认弹窗未关闭")
    toast_text = ""
    try:
        toast_text = page.locator(".toasts").first.inner_text(timeout=2000)
    except Exception:  # noqa: BLE001
        pass
    if "已删除文件" not in toast_text:
        raise AssertionError("删除文件后缺少中文 toast 反馈：%r" % toast_text)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)


# ------------------------------------------------------------------ audit-r2 回归（task-9）
def _progress_rail_state(page) -> dict:
    """读取顶部全局进度条 #globalProgress 的状态。"""
    return page.evaluate(
        "() => { const el = document.getElementById('globalProgress');"
        " if (!el) return { exists: false, hidden: true, active: false };"
        " return { exists: true, hidden: Boolean(el.hidden),"
        " active: el.classList.contains('is-active') }; }"
    )


def check_route_closes_confirm(ui: UI):
    """P1：hashchange（浏览器前进/后退）必须关闭 confirmDialog、解除滚动锁并回收焦点。"""
    page = ui.page
    ui.goto("/", ".home")
    page.click('.tool-card[data-tool="image-convert"]')
    page.wait_for_selector('.tool-view[data-tool="image-convert"]', state="visible", timeout=10000)

    _open_storage_via_sidebar(ui)
    page.wait_for_selector(".storage-layer .storage-actions .btn-danger", state="visible", timeout=8000)
    page.click(".storage-layer .storage-actions .btn-danger")
    page.wait_for_selector(".confirm-layer.is-open", state="visible", timeout=5000)
    if not page.evaluate("() => document.body.classList.contains('is-locked')"):
        raise AssertionError("确认弹窗打开时 body 未锁定滚动（is-locked）")
    ui.shot("route-closes-confirm.png", full_page=False)

    # 浏览器后退 → 回首页：浮层必须随路由整体关闭，不得跨路由存活。
    page.evaluate("() => history.back()")
    page.wait_for_selector(".home", state="visible", timeout=10000)
    try:
        page.wait_for_selector(".confirm-layer", state="detached", timeout=5000)
    except PWTimeoutError:
        raise AssertionError("浏览器后退后确认弹窗 .confirm-layer 仍残留")
    if page.locator(".storage-layer.is-open").count():
        raise AssertionError("浏览器后退后存储面板仍残留")
    if page.evaluate("() => document.body.classList.contains('is-locked')"):
        raise AssertionError("路由切换后 body 仍被锁定（is-locked）")
    focus = page.evaluate(
        "() => { const a = document.activeElement;"
        " return { connected: Boolean(a && document.contains(a)),"
        " id: a ? a.id : '', tag: a ? a.tagName : '',"
        " inGone: Boolean(a && a.closest && a.closest('.confirm-layer, .storage-layer')) }; }"
    )
    if not focus["connected"] or focus["inGone"] or focus["tag"] == "BODY":
        raise AssertionError("路由切换后焦点未回收（仍停在已移除/旧浮层或 body）：%r" % focus)
    if focus["id"] != "view":
        raise AssertionError("路由切换后焦点未交还新页面（#view）：%r" % focus)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    if page.locator(".confirm-layer").count():
        raise AssertionError("Esc 不应再作用于已关闭的旧确认弹窗")

    # 浏览器前进 → 回到工具页：同样不应出现浮层残留。
    page.evaluate("() => history.forward()")
    page.wait_for_selector('.tool-view[data-tool="image-convert"]', state="visible", timeout=10000)
    page.wait_for_timeout(300)
    if page.locator(".confirm-layer").count():
        raise AssertionError("浏览器前进后确认弹窗仍残留")
    if page.evaluate("() => document.body.classList.contains('is-locked')"):
        raise AssertionError("浏览器前进后 body 仍被锁定")


def check_palette_aria_cleared(ui: UI):
    """P2：命令面板从「有结果」切到「无结果」时，aria-activedescendant 必须清理。"""
    page = ui.page
    ui.goto("/", ".home")
    page.keyboard.press("Control+k")
    page.wait_for_selector(".palette", state="visible", timeout=5000)
    page.wait_for_selector("#paletteInput", state="visible", timeout=5000)
    page.fill("#paletteInput", "图片")
    page.wait_for_selector("#paletteList .palette-item", state="visible", timeout=5000)
    before = page.get_attribute("#paletteInput", "aria-activedescendant")
    if not before:
        raise AssertionError("正常结果下 aria-activedescendant 缺失（前置条件不满足）")
    page.fill("#paletteInput", "zzzzzz")
    page.wait_for_selector("#paletteEmpty", state="visible", timeout=5000)
    page.wait_for_timeout(250)
    value = page.get_attribute("#paletteInput", "aria-activedescendant")
    if value is not None:
        raise AssertionError("空结果后 aria-activedescendant 残留：%r" % value)
    ui.shot("palette-empty-aria.png", full_page=False)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    if page.locator(".palette").first.is_visible():
        raise AssertionError("空结果状态下 Esc 未关闭命令面板")


def check_pdf_pages(ui: UI):
    page = ui.page
    ui.goto("/#/tool/pdf-pages", '.tool-view[data-tool="pdf-pages"]')
    expect(page.locator(".pdf-pages")).to_be_hidden()
    page.locator("#primary-file-input").set_input_files(str(H.fixture("multi.pdf")))
    expect(page.locator(".pdf-page-card img:visible")).to_have_count(3)
    page.get_by_role("button", name="原第 3 页 前移").press("Enter")
    cards = page.locator(".pdf-page-card")
    assert cards.evaluate_all("(cards) => cards.map((card) => card.dataset.pdfPage)") == ["1", "3", "2"]
    page.get_by_role("button", name="原第 3 页 顺时针旋转 90 度").click()
    expect(cards.nth(1)).to_contain_text("90°")
    page.get_by_role("button", name="原第 1 页 移除").click()
    expect(cards).to_have_count(2)
    page.evaluate("location.hash = '#/tool/pdf-compress'")
    page.wait_for_selector('.tool-view[data-tool="pdf-compress"]')
    page.evaluate("location.hash = '#/tool/pdf-pages'")
    expect(cards).to_have_count(2)
    expect(cards.first).to_have_attribute("data-pdf-page", "3")
    expect(cards.first).to_contain_text("90°")
    with page.expect_response(lambda response: response.url.endswith("/api/pdf/pages")) as saved:
        page.get_by_role("button", name="另存 PDF").click()
    assert saved.value.ok, saved.value.text()
    expect(page.locator("[data-status]")).to_contain_text("已完成")
    page.get_by_role("button", name="恢复原始页面").click()
    expect(cards).to_have_count(3)
    expect(cards.nth(2)).not_to_contain_text("90°")
    page.get_by_role("button", name="放弃草稿").click()
    expect(page.locator(".pdf-pages")).to_be_hidden()
    expect(page.locator("[data-run]")).to_be_disabled()


def check_conversion_resume(ui: UI):
    page = ui.page
    route_path = "**/api/ffmpeg/convert/jobs"
    task_path = route_path + "/ui-convert"
    state = {"submissions": 0, "cancelled": False}

    def respond(route, data, status=200):
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps({"ok": True, "data": data}))

    def start(route):
        state["submissions"] += 1
        respond(route, {"task_id": "ui-convert"}, 202)

    def poll(route):
        if route.request.method == "DELETE":
            state["cancelled"] = True
        status = "cancelled" if state["cancelled"] else "processing"
        respond(route, {"status": status, "stage": "converting", "progress": 0.42, "elapsed_seconds": 3})

    page.route(route_path, start)
    page.route(task_path, poll)
    try:
        ui.goto("/#/tool/convert", '.tool-view[data-tool="convert"]')
        page.locator("#field-format").select_option("mp4")
        page.locator("#primary-file-input").set_input_files(str(H.fixture("sample.mp4")))
        page.locator("[data-run]").click()
        expect(page.locator("[data-status]")).to_contain_text("42%")
        page.evaluate("location.hash = '#/tool/qrcode'")
        page.wait_for_selector('.tool-view[data-tool="qrcode"]')
        assert _progress_rail_state(page)["hidden"]
        page.evaluate("location.hash = '#/tool/convert'")
        expect(page.locator("[data-status]")).to_contain_text("42%")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("[data-status]")).to_contain_text("42%")
        assert state["submissions"] == 1
        page.get_by_role("button", name="取消转换").click()
        expect(page.locator(".result-card.is-cancelled")).to_contain_text("未完成文件已清理")
        assert state["cancelled"]
        assert page.evaluate("sessionStorage.getItem('toolbox.conversion-task')") is None
    finally:
        page.evaluate("sessionStorage.removeItem('toolbox.conversion-task')")
        page.unroute(route_path, start)
        page.unroute(task_path, poll)


def mock_engines(route):
    refreshed = "refresh=1" in route.request.url
    engines = [
        {"id": name.lower(), "name": name, "available": refreshed or name != "FFprobe",
         "version": "1.0", "hint": "请安装 " + name}
        for name in ("Whisper", "FFmpeg", "FFprobe", "Tesseract", "Pandoc")
    ]
    engines[1]["subtitles"] = refreshed
    engines[3]["languages"] = ["eng", "chi_sim"] if refreshed else ["eng"]
    route.fulfill(json={"ok": True, "data": {"engines": engines, "whisper": {"models": []}}})


def check_qwen_options(ui: UI):
    page = ui.page
    calls = []
    pattern = "**/api/models**"
    def handle(route):
        if route.request.method != "GET":
            calls.append(route.request.url)
        route.fulfill(json={"ok": True, "data": {
            "package_available": False, "models": [], "qwen_ready": True,
            "qwen": [{"name": "qwen-align", "label": "字幕对齐", "size": 80, "unpacked": 80,
                      "qwen": True, "compatible": True, "installed": False, "pieces": [
                          {"filename": "model.safetensors", "size": 80, "url": "https://example.invalid/model"}
                      ]}]}})
    page.route(pattern, handle)
    page.route("**/api/capabilities*", mock_engines)
    try:
        ui.goto("/?qa=qwen#/tool/transcribe", "#field-model")
        model = page.locator("#field-model")
        output = page.locator("#field-qwen_output")
        model.select_option("")
        expect(output).to_be_visible()
        expect(model.locator("option:checked")).to_contain_text("Qwen3-ASR")
        model.select_option("qwen-asr")
        expect(output).to_be_visible()
        output.select_option("text")
        page.locator("#primary-file-input").set_input_files(str(H.fixture("sample.wav")))
        expect(page.locator("[data-run]")).to_be_enabled()
        output.select_option("subtitles")
        expect(page.locator("[data-run]")).to_be_disabled()
        expect(page.locator("#whisper-model-details")).to_contain_text("对齐")
        page.locator(".tool-view [data-models-open]").first.click()
        modal = page.locator(".model-dialog")
        modal.locator('[data-model="qwen-align"]').get_by_text("安装", exact=True).click()
        expect(modal).to_contain_text("Hugging Face")
        expect(modal).to_contain_text("SHA-256")
        modal.get_by_text("返回", exact=True).click()
        page.keyboard.press("Escape")
        output.select_option("text")
        page.locator("#field-language").select_option("yue")
        model.select_option("")
        expect(page.locator("#field-language")).to_have_value("yue")
        expect(output).to_be_visible()
        page.locator("#field-language").select_option("auto")
        assert not calls, calls
    finally:
        page.unroute(pattern, handle)
        page.unroute("**/api/capabilities*", mock_engines)
        ui.goto("/", ".home")


def check_model_manager(ui: UI):
    page = ui.page
    installs = []
    state = {"cached": False}
    pattern = "**/api/models**"

    def models(route):
        if route.request.method == "POST":
            installs.append(route.request.post_data_json)
            state["cached"] = True
            data = {"id": "qa-install"}
        else:
            data = {"package_available": True, "cache_directory": "D:/Models",
                    "models": [{"name": "base", "cached": state["cached"], "size_mb": 139,
                                "removable": state["cached"], "bytes": 0}],
                    "job": {"id": "qa-install", "name": "base", "status": "done"} if state["cached"] else None}
        route.fulfill(json={"ok": True, "data": data})

    page.route(pattern, models)
    page.route("**/api/capabilities*", mock_engines)
    try:
        ui.goto("/?qa=model-manager#/tool/transcribe", "#field-model")
        page.locator("#field-model").select_option("base")
        page.locator("#primary-file-input").set_input_files(str(H.fixture("sample.wav")))
        expect(page.locator("[data-run]")).to_be_disabled()
        page.click(".tool-view [data-models-open]")
        modal = page.locator(".model-dialog")
        modal.get_by_role("button", name="安装", exact=True).click()
        expect(modal).to_contain_text("SHA-256")
        modal.get_by_role("button", name="返回").click()
        page.keyboard.press("Escape")
        expect(modal).to_have_count(0)
        assert not installs
        page.click("#sidebar [data-models-open]")
        modal.get_by_role("button", name="安装", exact=True).click()
        modal.get_by_role("button", name="确认下载并安装").click()
        expect(modal).to_contain_text("已安装")
        assert installs == [{"name": "base", "source": "download", "confirm": True}]
        page.keyboard.press("Escape")
        expect(page.locator("[data-run]")).to_be_enabled()
        expect(page.locator("#field-model")).to_have_value("base")
    finally:
        page.unroute(pattern, models)
        page.unroute("**/api/capabilities*", mock_engines)
        ui.goto("/", ".home")


def check_download_manager(ui: UI):
    page = ui.page
    pattern = "**/api/models**"
    requests = []
    job = {"id": "qa-download", "status": "downloading", "source": "download",
           "name": "faster-runtime", "label": "加速运行库", "file_index": 2, "file_count": 3,
           "filename": "av-16.1.0-cp312-cp312-win_amd64.whl", "host": "files.pythonhosted.org",
           "total": 100000, "done": 54000, "bytes_per_second": 4096, "slow": True}

    def intercept(route):
        if route.request.method == "POST":
            requests.append(route.request.post_data_json)
            job.update(status="cancelled", message="安装已取消。")
        route.fulfill(json={"ok": True, "data": {
            "job": job, "cache_directory": "D:/" + "long-name" * 16, "package_available": True,
            "models": [{"name": "tiny", "size_mb": 75, "cached": True, "bytes": 1000}],
            "fast": [{"name": "faster-runtime", "fast": True, "size": 100000, "unpacked": 200000,
                      "partial_bytes": 54000, "installed": False, "label": "加速运行库"},
                     {"name": "faster-base", "fast": True, "size": 12345, "installed": True,
                      "bytes": 56789, "label": "专用模型"}],
        }})

    page.route(pattern, intercept)
    try:
        ui.goto("/?qa=download#/", ".home")
        page.click("#sidebar [data-models-open]")
        modal = page.locator(".model-dialog")
        expect(modal).to_contain_text("下载速度较慢")
        expect(modal).to_contain_text("文件 2/3 · files.pythonhosted.org")
        expect(modal).to_contain_text("4.0 KB/s")
        expect(modal).to_contain_text("54%")
        ui.shot("download-progress.png", full_page=False)
        job.update(parallel=True)
        expect(modal).to_contain_text("分段下载中")
        job.update(parallel=False)
        job.update(retry_in=3, retry=1, retry_limit=3)
        expect(modal).to_contain_text("3 秒后自动重试")
        modal.get_by_role("button", name="取消安装").click()
        expect(modal).to_contain_text("还需安装 加速运行库")
        ui.shot("model-filters.png", full_page=False)
        page.set_viewport_size({"width": 360, "height": 780})
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        modal.get_by_role("button", name="已安装 2").click()
        expect(modal.locator("[data-model]")).to_have_count(2)
        expect(modal.locator('[aria-pressed="true"]')).to_be_focused()
        modal.get_by_role("button", name="未完成 1").click()
        expect(modal.locator("[data-model]")).to_have_count(1)
        expect(modal.get_by_role("button", name="继续下载")).to_be_visible()
        modal.locator(".model-storage summary").click()
        expect(modal.locator(".model-storage details > div")).to_be_visible()
        assert modal.locator(".model-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        modal.locator(".model-storage summary").click()
        ui.shot("model-filters-mobile.png", full_page=False)
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 1440, "height": 900})
        job.update(status="error", message="下载暂时中断")
        page.click("#sidebar [data-models-open]")
        notice = modal.locator(".model-notice")
        expect(notice.get_by_role("button", name="导入")).to_be_visible()
        notice.get_by_role("button", name="继续下载").click()
        expect(modal).to_contain_text("确认下载并安装")
        assert requests == [{"id": "qa-download"}]
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})
        page.unroute(pattern, intercept)
        ui.goto("/", ".home")


def check_component_manager(ui: UI):
    page = ui.page
    installs = []

    def intercept(route):
        installs.append(route.request.post_data_json)
        route.fulfill(status=409, json={"ok": False, "error": "模拟离线"})

    page.route("**/api/models/install", intercept)
    try:
        ui.goto("/?qa=components#/", ".home")
        page.locator(".home-engines .engine-link").click()
        page.get_by_role("button", name="管理 FFmpeg", exact=True).click()
        panel = page.locator(".model-dialog")
        expect(panel.locator(".component-row").first).to_have_attribute("data-component", "ffmpeg")
        expect(panel.locator(".component-path")).to_have_count(6)
        panel.locator('[data-component="tesseract"]').get_by_role("button", name="安装", exact=True).click()
        expect(panel).to_contain_text("7-Zip")
        expect(panel).to_contain_text("SHA-256")
        panel.get_by_role("button", name="返回").click()
        assert not installs
        panel.locator('[data-component="pandoc"]').get_by_role("button", name="安装", exact=True).click()
        panel.get_by_role("button", name="确认下载并安装").click()
        expect(panel.get_by_role("alert")).to_contain_text("模拟离线")
        assert installs == [{"name": "pandoc", "source": "download", "confirm": True}]
        panel.get_by_role("button", name="语音模型").click()
        expect(panel.locator("[data-model=base]")).to_be_visible()
        page.keyboard.press("Escape")
    finally:
        page.unroute("**/api/models/install", intercept)
        ui.goto("/", ".home")


def check_engine_management(ui: UI):
    page = ui.page
    pattern = "**/api/capabilities*"
    page.route(pattern, mock_engines)
    try:
        ui.goto("/?qa=engines#/", ".home")
        expect(page.locator('.tool-card[data-tool="extract-frames"]')).to_contain_text("FFprobe")
        expect(page.locator('.tool-card[data-tool="burn-subtitles"]')).to_contain_text("libass")
        expect(page.locator('.tool-card[data-tool="subtitle-convert"] .engine-issue')).to_be_hidden()
        page.click("#onlyReady")
        expect(page.locator('.tool-card[data-tool="extract-frames"]')).to_have_count(0)
        expect(page.locator('.tool-card[data-tool="subtitle-convert"]')).to_be_visible()
        page.click("#onlyReady")
        page.locator(".home-engines .engine-link").click()
        expect(page.locator(".engine-row")).to_have_count(5)
        page.keyboard.press("Escape")
        expect(page.locator(".engine-dialog")).to_have_count(0)
        page.locator('.tool-card[data-tool="pdf-extract"]').click()
        page.locator("#primary-file-input").set_input_files(str(H.fixture("text.pdf")))
        page.locator("#field-language").select_option("chi_sim")
        page.locator("#field-ocr").select_option("missing")
        expect(page.locator(".engine-note")).to_contain_text("简体中文")
        expect(page.locator("[data-run]")).to_be_disabled()
        page.locator("#field-ocr").select_option("off")
        expect(page.locator("[data-run]")).to_be_enabled()
        page.locator("#field-ocr").select_option("missing")
        page.locator(".engine-note button").click()
        page.get_by_role("button", name="重新检测").click()
        expect(page.locator(".engine-dialog [role=status]")).to_contain_text("24 / 24")
        page.keyboard.press("Escape")
        expect(page.locator("[data-run]")).to_be_enabled()
        expect(page.locator("#field-language")).to_have_value("chi_sim")
        page.evaluate("location.hash = '#/'")
        expect(page.locator(".home")).to_be_visible()
        expect(page.locator(".tool-card .engine-issue:visible")).to_have_count(0)
    finally:
        page.unroute(pattern)
        ui.goto("/", ".home")


def check_transcription_resume(ui: UI):
    page = ui.page
    start_path = "**/api/transcribe"
    status_path = start_path + "/qa-transcription"
    model_path = "**/api/models"
    state = {"submitted": 0, "done": False}

    def respond(route, data):
        route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}))

    def start(route):
        state["submitted"] += 1
        state["payload"] = route.request.post_data_buffer
        respond(route, {"task_id": "qa-transcription"})

    def status(route):
        if state["done"]:
            respond(route, {"status": "done", "result": {"kind": "transcript", "empty": True, "files": []}})
        else:
            respond(route, {"status": "processing", "stage": "transcribing", "progress": 0.4})

    page.route(start_path, start)
    page.route(status_path, status)
    page.route(model_path, lambda route: respond(route, {
        "package_available": True, "current": "base", "models": [{"name": "base", "cached": True}],
    }))
    page.route("**/api/capabilities*", mock_engines)
    try:
        ui.goto("/?qa=transcribe#/tool/transcribe", '.tool-view[data-tool="transcribe"]')
        language = page.locator("#field-language")
        expect(language).to_have_value("auto")
        expect(language.locator("option")).to_have_count(11)
        mode = page.locator("#field-segmentation")
        expect(mode).to_have_value("whole")
        mode.select_option("pauses")
        language.select_option("zh")
        page.locator("#primary-file-input").set_input_files(str(H.fixture("sample.wav")))
        page.locator("[data-run]").click()
        expect(page.locator("[data-status]")).to_contain_text("40%")
        page.evaluate("location.hash = '#/tool/qrcode'")
        page.wait_for_selector('.tool-view[data-tool="qrcode"]')
        page.evaluate("location.hash = '#/tool/transcribe'")
        expect(page.locator("[data-status]")).to_contain_text("40%")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("[data-status]")).to_contain_text("40%")
        state["done"] = True
        expect(page.locator("[data-status]")).to_contain_text("已完成")
        assert state["submitted"] == 1
        assert b'name="language"\r\n\r\nzh\r\n' in state["payload"]
        assert b'name="segmentation"\r\n\r\npauses\r\n' in state["payload"]
        expect(mode).to_have_value("pauses")
        mode.select_option("whole")
        expect(language).to_have_value("zh")
        language.select_option("auto")
        assert page.evaluate("sessionStorage.getItem('toolbox.task.transcribe')") is None
    finally:
        page.unroute("**/api/capabilities*")
        page.evaluate("sessionStorage.removeItem('toolbox.task.transcribe')")
        page.unroute(start_path)
        page.unroute(status_path)
        page.unroute(model_path)


def check_transcription_cancel_and_replace(ui: UI):
    page = ui.page
    submitted = []
    start_path = "**/api/transcribe"
    status_path = start_path + "/replace-*"
    cancelled = set()

    def start(route):
        submitted.append(route.request.post_data_buffer)
        route.fulfill(json={"ok": True, "data": {"task_id": f"replace-{len(submitted)}"}})

    def status(route):
        number = int(route.request.url.rsplit("-", 1)[-1])
        if route.request.method == "DELETE":
            cancelled.add(number)
        if number in cancelled:
            route.fulfill(json={"ok": True, "data": {"status": "cancelled"}})
            return
        route.fulfill(json={"ok": True, "data": {
            "status": "processing", "stage": "transcribing", "progress": number / 10,
        }})

    page.route(start_path, start)
    page.route(status_path, status)
    page.route("**/api/models", lambda route: route.fulfill(json={"ok": True, "data": {
        "package_available": True, "current": "base", "models": [{"name": "base", "cached": True}],
    }}))
    page.route("**/api/capabilities*", mock_engines)
    try:
        ui.goto("/?qa=transcribe#/tool/transcribe", '.tool-view[data-tool="transcribe"]')
        for number, name in enumerate(("first.wav", "second.wav"), 1):
            page.locator("#primary-file-input").set_input_files({
                "name": name, "mimeType": "audio/wav", "buffer": H.fixture("sample.wav").read_bytes(),
            })
            page.locator("[data-run]").click()
            expect(page.locator("[data-status]")).to_contain_text(f"{number * 10}%")
            assert len(submitted) == number and name.encode() in submitted[-1]
            page.locator("[data-cancel]").click()
            expect(page.locator("[data-status]")).to_contain_text("转写已取消")
            assert number in cancelled
            assert page.evaluate("sessionStorage.getItem('toolbox.task.transcribe')") is None
    finally:
        page.unroute("**/api/capabilities*")
        page.evaluate("sessionStorage.removeItem('toolbox.task.transcribe')")
        page.unroute(start_path)
        page.unroute(status_path)
        page.unroute("**/api/models")


def check_simultaneous(ui):
    """Two transcriptions, one conversion, refresh, two cancellations and task recovery."""
    page = ui.page
    started = []
    cancelled = set()
    def respond(route, data):
        route.fulfill(json={"ok": True, "data": data})
    def submit(route):
        task = "speech" + str(len(started)) if route.request.url.endswith("transcribe") else "video"
        started.append(task)
        respond(route, {"task_id": task})
    def status(name):
        return {"status": "cancelled" if name in cancelled else "processing",
                "stage": "queued" if name == "speech1" else "transcribing" if name == "speech0" else "converting",
                "progress": 0.25, "elapsed_seconds": 2}
    def poll(route):
        name = route.request.url.split("/")[-1]
        if route.request.method == "DELETE":
            cancelled.add(name)
        respond(route, status(name))
    def summary(route):
        respond(route, {"items": [dict(status(name), task_id=name, tool="convert" if name == "video" else "transcribe",
                                       filename=name + ".wav", params={}) for name in started]})
    def models(route):
        respond(route, {"package_available": True, "models": [{"name": "base", "cached": True}]})
    routes = {"**/api/tasks": summary, "**/api/transcribe": submit, "**/api/transcribe/speech*": poll,
              "**/api/ffmpeg/convert/jobs": submit, "**/api/ffmpeg/convert/jobs/video": poll,
              "**/api/models": models, "**/api/capabilities*": mock_engines}
    for pattern, handler in routes.items():
        page.route(pattern, handler)
    try:
        ui.goto("/?multi#/tool/transcribe", "#field-model")
        for index in range(2):
            page.locator("#primary-file-input").set_input_files(str(H.fixture("sample.wav")))
            page.locator("[data-run]").click()
            expect(page.locator("[data-status]")).to_contain_text("排队" if index else "25%")
            if not index:
                page.get_by_text("留在后台，提交新任务").click()
        page.evaluate("location.hash = '#/tool/convert'")
        page.wait_for_selector('[data-tool="convert"] #primary-file-input', state="attached")
        page.locator("#primary-file-input").set_input_files(str(H.fixture("sample.mp4")))
        page.locator("[data-run]").click()
        expect(page.locator("[data-status]")).to_contain_text("25%")
        page.reload()
        page.locator("#tasksBtn").click()
        expect(page.locator(".task-item")).to_have_count(3)
        page.locator('[data-task="speech1"]').get_by_text("取消任务").click()
        expect(page.locator('[data-task="speech1"] .task-state')).to_have_text("已取消")
        page.locator('[data-task="speech0"]').get_by_text("查看进度").click()
        expect(page.locator("[data-status]")).to_contain_text("25%")
        page.locator("[data-cancel]").click()
        expect(page.locator("[data-status]")).to_contain_text("转写已取消")
        assert started == ["speech0", "speech1", "video"] and cancelled == {"speech0", "speech1"}
    finally:
        for pattern in routes:
            page.unroute(pattern)
        page.evaluate("sessionStorage.removeItem('toolbox.conversion-task')")
        page.evaluate("sessionStorage.removeItem('toolbox.task.transcribe')")


def check_global_progress_reset(ui: UI):
    """P2：任务进行中切换路由，必须复位顶部全局进度条、清掉运行中标记。"""
    page = ui.page
    ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
    page.locator('.tool-view input[type="file"]').first.set_input_files(str(H.fixture("sample.png")))
    page.wait_for_timeout(500)

    pending = []

    def stall(route):
        pending.append(route)

    page.route("**/api/image/convert", stall)
    try:
        page.locator('.tool-view [data-run], .tool-view .btn-primary').first.click()
        page.wait_for_selector(".run-cancel", state="visible", timeout=8000)
        state = _progress_rail_state(page)
        if not (state["exists"] and not state["hidden"] and state["active"]):
            raise AssertionError("运行中 #globalProgress 未进入进行中态：%r" % state)
        ui.shot("global-progress-running.png", full_page=False)

        page.click('[data-nav-group="text"]')
        page.click('.tool-card[data-tool="qrcode"]')
        page.wait_for_selector('.tool-view[data-tool="qrcode"]', state="visible", timeout=10000)
        page.wait_for_timeout(700)
        state = _progress_rail_state(page)
        if not state["hidden"] or state["active"]:
            raise AssertionError("切换路由后 #globalProgress 未复位（仍可见/is-active）：%r" % state)
        if page.locator(".run-cancel:visible").count():
            raise AssertionError("切换路由后旧工作台的取消按钮仍残留在 DOM")
        ui.shot("global-progress-reset.png", full_page=False)
    finally:
        abort_pending(pending)
        page.unroute("**/api/image/convert", stall)


def check_number_validation(ui: UI):
    """P3：number 字段越界时客户端拦截（不发请求、中文就地提示、修正后可运行）。"""
    page = ui.page
    ui.goto("/#/tool/audio-trim", '.tool-view[data-tool="audio-trim"]')
    page.locator('.tool-view input[type="file"]').first.set_input_files(str(H.fixture("sample.wav")))
    page.wait_for_timeout(500)
    requests = []

    def on_request(request):
        if "/api/media/audio-trim" in request.url:
            requests.append(request.url)

    page.on("request", on_request)
    try:
        run = page.locator('.tool-view [data-run]').first
        if run.count() == 0:
            run = page.locator(".tool-view .btn-primary").first
        page.fill("#field-start", "-5")
        page.wait_for_timeout(300)
        if run.is_disabled():
            raise AssertionError("已选文件且字段非空时运行按钮仍 disabled（前置条件不满足）")
        run.click()
        page.wait_for_timeout(700)
        if requests:
            raise AssertionError("数字越界时仍向后端发出请求：%r" % requests)
        errors = page.locator(".tool-view .field-error")
        if errors.count() == 0:
            raise AssertionError("数字越界后缺少就地中文提示 .field-error")
        error_text = errors.first.inner_text()
        if "不能小于" not in error_text:
            raise AssertionError("数字越界提示文案不可读：%r" % error_text)
        toast_text = ""
        try:
            toast_text = page.locator(".toasts").first.inner_text(timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        if "不能小于" not in toast_text:
            raise AssertionError("数字越界后缺少 toast 提示：%r" % toast_text)
        if page.locator(".run-cancel:visible").count():
            raise AssertionError("校验失败后仍进入运行中状态（取消按钮可见）")
        if run.is_disabled():
            raise AssertionError("校验失败后运行按钮未恢复可用")
        invalid = page.evaluate(
            "() => { const el = document.getElementById('field-start');"
            " return { exists: Boolean(el),"
            " invalid: el ? el.getAttribute('aria-invalid') : null,"
            " cls: el ? el.classList.contains('is-invalid') : false,"
            " focused: document.activeElement === el }; }"
        )
        if not invalid["exists"] or invalid["invalid"] != "true" or not invalid["cls"]:
            raise AssertionError("非法字段缺少 aria-invalid/.is-invalid：%r" % invalid)
        if not invalid["focused"]:
            raise AssertionError("非法字段未获得焦点：%r" % invalid)
        ui.shot("number-validation.png", full_page=False)

        page.fill("#field-start", "0")
        page.wait_for_timeout(400)
        if page.locator(".tool-view .field-error").count():
            raise AssertionError("修正数值后就地提示未清除")
        still = page.evaluate(
            "() => document.getElementById('field-start').hasAttribute('aria-invalid')"
        )
        if still:
            raise AssertionError("修正数值后 aria-invalid 未清除")
        run.click()
        page.wait_for_timeout(1200)
        if not requests:
            raise AssertionError("修正数值后提交仍被客户端拦截（未发出请求）")

        # 同族问题（audit-r2 P07b 附带）：副文件槽位必须按 accept 校验类型，而不是只看大小。
        ui.goto("/#/tool/burn-subtitles", '.tool-view[data-tool="burn-subtitles"]')
        slot = page.locator('.tool-view [data-file-slot="srt"]').first
        if slot.count() == 0:
            raise AssertionError("字幕烧录页缺少副文件槽位 [data-file-slot=srt]")
        page.locator("#field-srt").set_input_files(str(H.fixture("sample.png")))
        page.wait_for_timeout(500)
        if "sample.png" in slot.inner_text():
            raise AssertionError("错误类型的副文件未被拒绝，槽位显示：%r" % slot.inner_text())
        bad_toast = ""
        try:
            bad_toast = page.locator(".toasts").first.inner_text(timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        if "不支持" not in bad_toast:
            raise AssertionError("副文件类型不符时缺少中文 toast：%r" % bad_toast)
        page.locator("#field-srt").set_input_files(str(H.fixture("sample.srt")))
        page.wait_for_timeout(500)
        if "sample.srt" not in slot.inner_text():
            raise AssertionError("合法 .srt 副文件未被接受：%r" % slot.inner_text())
    finally:
        page.remove_listener("request", on_request)


def check_param_clamp(ui: UI):
    """P3：被污染/越界的持久化参数在恢复时按 DOM 夹取，显示值 = 提交值。"""
    page = ui.page
    ui.goto("/", ".home")
    page.evaluate(
        "(raw) => localStorage.setItem('toolbox.params.image-convert', raw)",
        json.dumps({"format": "nope", "quality": "999"}),
    )
    try:
        ui.goto("/#/tool/image-convert", '.tool-view[data-tool="image-convert"]')
        page.wait_for_timeout(400)
        quality = page.evaluate(
            "() => { const el = document.getElementById('field-quality');"
            " return el ? { value: el.value, min: el.min, max: el.max } : null; }"
        )
        if not quality:
            raise AssertionError("图片工具缺少 quality 数字控件 #field-quality")
        if quality["value"] != quality["max"]:
            raise AssertionError("越界参数未被夹取到 max=%r：%r" % (quality["max"], quality))
        display = page.locator(".tool-view .field-range .field-value").first.inner_text()
        if str(quality["value"]) not in display:
            raise AssertionError("滑块显示值与内部值不一致：显示 %r 内部 %r" % (display, quality["value"]))

        captured = {}

        def capture(route):
            try:
                buffer = route.request.post_data_buffer or b""
                captured["body"] = buffer.decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                captured["body"] = route.request.post_data or ""
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "ok": True, "message": "转换完成",
                    "data": {"kind": "files", "files": [], "text": None, "html": None,
                             "fields": None, "meta": [], "preview": None},
                }),
            )

        page.route("**/api/image/convert", capture)
        try:
            page.locator('.tool-view input[type="file"]').first.set_input_files(str(H.fixture("sample.png")))
            page.wait_for_timeout(500)
            page.locator('.tool-view [data-run], .tool-view .btn-primary').first.click()
            deadline = time.time() + 10
            while time.time() < deadline and not captured.get("body"):
                page.wait_for_timeout(200)
            body = captured.get("body") or ""
            if 'name="quality"' not in body:
                raise AssertionError("multipart 请求体缺少 quality 字段：%r" % body[:300])
            match = re.search(r'name="quality"\r?\n\r?\n([^\r\n]+)', body)
            if not match:
                raise AssertionError("无法解析 multipart quality 值：%r" % body[:500])
            submitted = match.group(1).strip()
            if submitted != str(quality["value"]):
                raise AssertionError(
                    "提交值 %r 与显示值 %r 不一致（参数夹取失败）" % (submitted, quality["value"])
                )
            ui.shot("param-clamp.png", full_page=False)
        finally:
            page.unroute("**/api/image/convert", capture)
    finally:
        page.evaluate("() => localStorage.removeItem('toolbox.params.image-convert')")


# ------------------------------------------------------------------ 主流程
def resolve_base(args) -> tuple[str, bool]:
    explicit = args.base or os.environ.get("TEST_BASE") or os.environ.get("TOOLBOX_TEST_BASE")
    if explicit:
        return H.parse_base(explicit), False
    return "http://127.0.0.1:%d" % args.port, True


def main(argv=None) -> int:
    H.setup_stdout()
    parser = argparse.ArgumentParser(description=f"Toolbox {H.VERSION} UI 巡检（Playwright）")
    parser.add_argument("--port", type=int, default=H.DEFAULT_PORT, help="自动启动服务端口（默认 5099）")
    parser.add_argument("--base", default=None, help="复用已运行服务 URL（也可 TEST_BASE）")
    parser.add_argument("--no-start-server", action="store_true", help="只连已有服务")
    parser.add_argument("--keep-server", action="store_true", help="保留测试服务进程")
    parser.add_argument("--json-out", default=None, help="结果 JSON 输出路径")
    parser.add_argument("--list", action="store_true", help="列出巡检项")
    args = parser.parse_args(argv)

    if args.list:
        names = [
            "首页渲染",
            "深色主题",
            "移动端布局",
            "命令面板 Ctrl+K",
            "历史抽屉",
            "错误态渲染",
            "对比度（浅/深两套主题）",
            "移动端侧栏 a11y + 44px 触控目标",
            "畸形 hash 回退首页",
            "参数记忆 / Ctrl+Enter / HTML 清洗",
            "确认弹窗 / 长任务取消",
            "路由浮层 / 进度条 / 数字校验 / 参数夹取（audit-r2）",
        ]
        names += ["路由 #%s %s" % (t[0], t[1]) for t in TOOLS]
        names += ["真实流程 %s" % t[0] for t in FLOWS]
        print("\n".join("  - " + n for n in names))
        return 0

    if PW_IMPORT_ERROR is not None:
        print("基础设施错误：Playwright 不可用：%s" % PW_IMPORT_ERROR)
        return 2
    if not (H.FIXTURES / "sample.png").exists():
        print("夹具缺失：%s\n请先运行：py tests/make_fixtures.py" % H.FIXTURES)
        return 2

    base, should_start = resolve_base(args)
    server = None
    if should_start and not args.no_start_server:
        try:
            server = H.start_server(port=args.port, keep_data=args.keep_server)
        except Exception as exc:
            print("基础设施错误：无法启动隔离测试服务")
            print(str(exc))
            return 2
    else:
        if not H.wait_health(base, timeout=30):
            print("基础设施错误：%s 不可达（/api/health 未就绪）" % base)
            return 2
        print("复用已有服务：%s" % base)

    reporter = H.Reporter(f"Toolbox {H.VERSION} UI 巡检")
    print("被测服务：%s" % base)
    print("截图目录：%s" % H.SCREENSHOTS)
    start_time = time.time()
    browser = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                locale="zh-CN",
                color_scheme="light",
            )
            page = context.new_page()
            ui = UI(page, base, reporter, isolated=server is not None)

            # 1. 首页
            reporter.section("首页与外壳")
            index = ui.step("home")
            reporter.check("首页渲染（24 工具卡/分类/引擎概览/令牌）", guarded(ui, "home", lambda: check_home(ui)))
            reporter.check("分类、搜索、收藏及跨端口恢复", guarded(ui, "catalog", lambda: check_catalog(ui)))
            reporter.check("组件来源、依赖、确认与离线失败", guarded(ui, "components", lambda: check_component_manager(ui)))
            reporter.check("Qwen 纯文本、字幕依赖和安装确认", guarded(ui, "qwen", lambda: check_qwen_options(ui)))
            reporter.check("模型管理仅在确认后提交安装并同步转写页", guarded(ui, "models", lambda: check_model_manager(ui)))
            reporter.check("慢速提示、取消重试、模型筛选与失败恢复", guarded(ui, "downloads", lambda: check_download_manager(ui)))
            reporter.check("首页 console 无 error", lambda: ui.check_no_console("首页", index))

            # 2. 各工具路由
            reporter.section("工具路由")
            route_console_failures = []
            for tool_id, name, _group, _has_file in TOOLS:
                index = ui.step("route:" + tool_id)
                reporter.check(
                    "路由 #%s %s 渲染" % (tool_id, name),
                    guarded(ui, "tool-" + tool_id, lambda tool_id=tool_id, name=name: check_route(ui, tool_id, name)),
                )
                try:
                    ui.check_no_console("#" + tool_id, index)
                    reporter.add("PASS", "路由 #%s console 无 error" % tool_id)
                except AssertionError as exc:
                    reporter.add("FAIL", "路由 #%s console 无 error" % tool_id, str(exc))
                    route_console_failures.append(tool_id)

            # 3. 深色 / 移动端
            reporter.section("主题与响应式")
            index = ui.step("theme-dark")
            reporter.check("深色主题（data-theme=dark + 截图）", guarded(ui, "dark", lambda: check_dark(ui)))
            reporter.check("深色主题 console 无 error", lambda: ui.check_no_console("深色主题", index))
            index = ui.step("contrast")
            reporter.check(
                "对比度：--ink-3 与主按钮文字 ≥ 4.5:1（浅/深两套主题）",
                guarded(ui, "contrast", lambda: check_contrast(ui)),
            )
            reporter.check("对比度检查 console 无 error", lambda: ui.check_no_console("对比度", index))
            index = ui.step("mobile")
            reporter.check("移动端 390x844 无横向滚动 + 截图", guarded(ui, "mobile", lambda: check_mobile(ui)))
            reporter.check("移动端 console 无 error", lambda: ui.check_no_console("移动端", index))
            index = ui.step("mobile-drawer")
            reporter.check(
                "移动端侧栏 a11y（关闭不可聚焦/打开焦点移入/Esc 还原）+ 触控目标 ≥ 44px",
                guarded(ui, "mobile-nav", lambda: check_mobile_drawer(ui)),
            )
            reporter.check("移动端侧栏 console 无 error", lambda: ui.check_no_console("移动端侧栏", index))

            # 4. 快捷键覆盖层
            reporter.section("命令面板与历史抽屉")
            index = ui.step("palette")
            reporter.check("命令面板 Ctrl+K 搜索并跳转", guarded(ui, "palette", lambda: check_palette(ui)))
            reporter.check("缩短视口后命令面板中文输入、选项可见及导航",
                           guarded(ui, "palette-reduced", lambda: check_reduced_height(ui)))
            reporter.check("命令面板 console 无 error", lambda: ui.check_no_console("命令面板", index))
            index = ui.step("overlay-a11y")
            reporter.check(
                "抽屉 inert / 命令面板 listbox / textarea 可访问名称",
                guarded(ui, "a11y", lambda: check_overlay_a11y(ui)),
            )
            reporter.check("可访问性检查 console 无 error", lambda: ui.check_no_console("可访问性", index))

            # 5. 真实流程
            reporter.section("真实流程（图片转换 / 二维码 / 校验和）")
            for tool_id, upload, text in FLOWS:
                index = ui.step("flow:" + tool_id)
                reporter.check(
                    "真实流程 %s" % tool_id,
                    guarded(ui, "result-" + tool_id, lambda tool_id=tool_id, upload=upload, text=text: run_flow(ui, tool_id, upload, text)),
                )
                reporter.check(
                    "流程 %s console 无 error" % tool_id,
                    lambda index=index, tool_id=tool_id: ui.check_no_console("流程 " + tool_id, index),
                )

            index = ui.step("image-batch-flow")
            reporter.check("图片队列切换保留、键盘排序、重试与 ZIP 下载", lambda: check_image_batch(ui))
            reporter.check("图片队列可触屏排序", lambda: check_image_queue_touch_order(ui))
            reporter.check("图片批处理 console 无 error", lambda: ui.check_no_console("图片批处理", index))

            index = ui.step("subtitle-convert-flow")
            reporter.check("字幕批量转换、逐文件预览与导入烧录", lambda: check_subtitle_flow(ui))
            reporter.check("字幕转换 console 无 error", lambda: ui.check_no_console("字幕转换", index))

            # 6. 历史抽屉与错误态
            reporter.section("历史抽屉与错误态")
            index = ui.step("history-drawer")
            reporter.check(
                "历史抽屉展示最近记录 + 截图",
                guarded(ui, "history", lambda: check_history_drawer(ui)),
            )
            reporter.check("历史抽屉 console 无 error", lambda: ui.check_no_console("历史抽屉", index))
            reporter.check("历史按日分组、搜索、分页与窄屏长文件名", guarded(ui, "history-search", lambda: check_history_search(ui)))
            index = ui.step("error-state")
            reporter.check(
                "错误态渲染（.result-card.is-error + 中文文案 + 输入保留）",
                guarded(ui, "error", lambda: check_error_state(ui)),
            )
            reporter.check("错误态 console 无 error", lambda: ui.check_no_console("错误态", index))

            # 6.5 体验闭环（P2 修复验证）
            reporter.section("体验闭环（记忆/键盘/XSS/确认/取消/畸形 hash）")
            index = ui.step("hash-guard")
            reporter.check(
                "畸形 hash 回退首页 + 中文提示",
                guarded(ui, "hash-guard", lambda: check_hash_guard(ui)),
            )
            reporter.check("畸形 hash console 无 error", lambda: ui.check_no_console("畸形 hash", index))
            index = ui.step("param-memory")
            reporter.check(
                "参数记忆（刷新后 select/range 恢复）",
                guarded(ui, "param-memory", lambda: check_param_memory(ui)),
            )
            reporter.check("参数记忆 console 无 error", lambda: ui.check_no_console("参数记忆", index))
            index = ui.step("ctrl-enter")
            reporter.check(
                "Ctrl+Enter 直接运行",
                guarded(ui, "ctrl-enter", lambda: check_ctrl_enter(ui)),
            )
            reporter.check("Ctrl+Enter console 无 error", lambda: ui.check_no_console("Ctrl+Enter", index))
            index = ui.step("sanitize")
            reporter.check(
                "markdown HTML 清洗（script/事件属性/javascript: URL 均移除）",
                guarded(ui, "sanitize", lambda: check_sanitize(ui)),
            )
            reporter.check("HTML 清洗 console 无 error", lambda: ui.check_no_console("HTML 清洗", index))
            index = ui.step("confirm-dialog")
            reporter.check(
                "确认弹窗（alertdialog/Esc 关闭/危险按钮红色）",
                guarded(ui, "confirm", lambda: check_confirm_dialog(ui)),
            )
            reporter.check("确认弹窗 console 无 error", lambda: ui.check_no_console("确认弹窗", index))
            index = ui.step("cancel")
            reporter.check(
                "长任务取消（取消按钮/已取消状态/可立即重试/输入保留）",
                guarded(ui, "cancel", lambda: check_cancel(ui)),
            )
            reporter.check("取消任务 console 无 error", lambda: ui.check_no_console("取消任务", index))

            # 6.6 WP4 存储管理与单文件删除
            reporter.section("存储管理与单文件删除")
            index = ui.step("storage-panel")
            reporter.check(
                "存储面板（侧栏+命令面板入口/统计/分类/清理入口）",
                guarded(ui, "storage-light", lambda: check_storage_panel(ui)),
            )
            reporter.check("存储面板 console 无 error", lambda: ui.check_no_console("存储面板", index))
            index = ui.step("storage-actions")
            reporter.check(
                "存储清理走 confirmDialog（分类/全部/Esc 取消）",
                guarded(ui, "storage-confirm", lambda: check_storage_actions(ui)),
            )
            reporter.check("存储清理 console 无 error", lambda: ui.check_no_console("存储清理", index))
            index = ui.step("storage-dark")
            reporter.check(
                "存储面板深色主题",
                guarded(ui, "storage-dark", lambda: check_storage_dark(ui)),
            )
            reporter.check("存储面板深色 console 无 error", lambda: ui.check_no_console("存储面板深色", index))
            index = ui.step("storage-mobile")
            reporter.check(
                "存储面板移动端（不溢出/按钮 ≥44px/焦点回收）",
                guarded(ui, "storage-mobile", lambda: check_storage_mobile(ui)),
            )
            reporter.check("存储面板移动端 console 无 error", lambda: ui.check_no_console("存储面板移动端", index))
            index = ui.step("history-file-delete")
            reporter.check(
                "历史抽屉单文件删除（confirmDialog/取消/刷新）",
                guarded(ui, "history-file-delete", lambda: check_history_file_delete(ui)),
            )
            reporter.check("单文件删除 console 无 error", lambda: ui.check_no_console("单文件删除", index))

            # 6.7 第二轮缺陷回归（audit-r2 / task-9）
            reporter.section("第二轮缺陷回归（路由浮层/命令面板 ARIA/进度条/数字校验/参数夹取）")
            index = ui.step("r2-route-confirm")
            reporter.check(
                "路由切换关闭确认弹窗 + 解除滚动锁 + 焦点回收",
                guarded(ui, "r2-route-confirm", lambda: check_route_closes_confirm(ui)),
            )
            reporter.check("路由浮层回归 console 无 error", lambda: ui.check_no_console("路由浮层回归", index))
            index = ui.step("r2-palette-aria")
            reporter.check(
                "命令面板空结果时 aria-activedescendant 清理",
                guarded(ui, "r2-palette-aria", lambda: check_palette_aria_cleared(ui)),
            )
            reporter.check("命令面板 ARIA 回归 console 无 error", lambda: ui.check_no_console("命令面板 ARIA 回归", index))
            index = ui.step("r2-progress")
            reporter.check(
                "任务中切换路由复位全局进度条",
                guarded(ui, "r2-progress", lambda: check_global_progress_reset(ui)),
            )
            reporter.check("全局进度条回归 console 无 error", lambda: ui.check_no_console("全局进度条回归", index))
            reporter.check("引擎管理、缺件提示与重新检测", lambda: check_engine_management(ui))
            index = ui.step("conversion-resume")
            reporter.check("后台转码切换恢复、刷新恢复与取消", lambda: check_conversion_resume(ui))
            reporter.check("语音识别切换和刷新恢复同一任务", lambda: check_transcription_resume(ui))
            reporter.check("语音识别取消任务后更换文件", lambda: check_transcription_cancel_and_replace(ui))
            reporter.check("PDF 页面缩略图、键盘重排、旋转删页与另存", lambda: check_pdf_pages(ui))
            reporter.check("后台转码 console 无 error", lambda: ui.check_no_console("后台转码", index))
            reporter.check("同工具并发任务、排队、刷新与独立取消", lambda: check_simultaneous(ui))
            import workbench_check
            index = ui.step("workbench-260")
            import next_check
            import rc5_media_check
            import rc5_workbench_check
            extra = [next_check.checksum_batch, next_check.batch_failure, next_check.video_options,
                     next_check.webvtt, next_check.lost_acknowledgement, next_check.unsaved_warning]
            if ui.isolated:
                import qa281_limits
                import qa281_results
                import qa281_speech
                import qa281_workspace
                import qa290_preflight
                import qa291_batch
                extra += [rc5_workbench_check.draft_consent, rc5_workbench_check.encoding_editors,
                          rc5_workbench_check.replace_completed, rc5_media_check.batch_warnings,
                          qa281_workspace.generic_mkv, qa281_workspace.markdown_refresh,
                          qa281_workspace.visible_primary, qa281_limits.upload_limits,
                          qa281_results.deleted_results, qa281_results.checksum_resume,
                          qa281_results.numbered_downloads, qa281_speech.check_speech_models,
                          qa281_speech.check_subtitle_search, qa281_speech.check_srt_download,
                          qa290_preflight.inspect_tracks, qa290_preflight.stale_plan,
                          qa290_preflight.preflight_release, qa290_preflight.preflight_invalid_response,
                          *qa291_batch.SCENARIOS]
            if os.getenv("TOOLBOX_TEST_SPEECH_WAV"):
                extra.append(next_check.speech_batch)
            for scenario in (*extra, workbench_check.editor, workbench_check.large_editor, workbench_check.batch,
                             workbench_check.batch_controls, workbench_check.batch_tracks):
                def exercise(scenario=scenario):
                    # Each independent scenario owns a tab. Reload tests still use
                    # the same tab, including the original session queue.
                    tab = context.new_page()
                    case = UI(tab, base, reporter, isolated=ui.isolated)
                    case.step(scenario.__name__)
                    try:
                        case.goto("/?qa=" + scenario.__name__ + "#/", ".home")
                        scenario(tab)
                    except Exception:
                        case.shot_on_failure(scenario.__name__)
                        raise
                    finally:
                        tab.close()
                        ui.console_errors.extend(case.console_errors)
                        ui.network_logs.extend(case.network_logs)
                reporter.check("工作台 " + scenario.__name__, exercise)
            reporter.check("2.6 工作台 console 无 error", lambda: ui.check_no_console("2.6", index))
            index = ui.step("r2-number")
            reporter.check(
                "数字越界客户端拦截（无请求/中文提示/可恢复）",
                guarded(ui, "r2-number", lambda: check_number_validation(ui)),
            )
            reporter.check("数字校验回归 console 无 error", lambda: ui.check_no_console("数字校验回归", index))
            index = ui.step("r2-param-clamp")
            reporter.check(
                "参数记忆越界夹取（显示值=提交值）",
                guarded(ui, "r2-param-clamp", lambda: check_param_clamp(ui)),
            )
            reporter.check("参数夹取回归 console 无 error", lambda: ui.check_no_console("参数夹取回归", index))

            index = ui.step("output-cache")
            reporter.check("单删和批量清理同步工作台结果及历史下载", lambda: check_output_cache_after_delete(ui))
            reporter.check("输出同步 console 无 error", lambda: ui.check_no_console("输出同步", index))

            # 7. 汇总 console
            reporter.section("汇总")
            if not ui.console_errors:
                reporter.add("PASS", "全局 console/pageerror 无错误")
            else:
                reporter.add(
                    "FAIL",
                    "全局 console/pageerror 无错误",
                    "共 %d 条：\n%s"
                    % (len(ui.console_errors), "\n".join(ui.console_errors[:30])),
                )
            reporter.add(
                "PASS",
                "预期内网络日志（错误态 4xx 触发）",
                "%d 条%s"
                % (
                    len(ui.network_logs),
                    ("：\n" + "\n".join(ui.network_logs[:10])) if ui.network_logs else "",
                ),
            )
            shots = sorted(p.name for p in H.SCREENSHOTS.glob("*.png"))
            reporter.add("PASS", "截图输出（%d 张）" % len(shots), ", ".join(shots[:40]))
            browser.close()
            browser = None
    except Exception as exc:  # noqa: BLE001
        print("基础设施/浏览器错误：%s" % exc)
        traceback.print_exc()
        return 2
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
        if server is not None and not args.keep_server:
            server.stop()
            print("\n[stop] 测试服务已停止")

    code = reporter.summary()
    print("总用时 %.1fs" % (time.time() - start_time))
    out = args.json_out or str(H.artifact_path("ui-results.json"))
    try:
        reporter.dump_json(Path(out))
        print("结果 JSON：%s" % out)
    except Exception as exc:  # noqa: BLE001
        print("结果 JSON 写入失败：%s" % exc)
    return code


if __name__ == "__main__":
    sys.exit(main())
