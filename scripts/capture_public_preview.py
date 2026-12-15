#!/usr/bin/env python3
"""从运行中的公开版应用抓取 README「界面预览」截图。

只使用公开脱敏演示数据：
- 从 ``data/gd_demo_public/`` 取 12 条语料生成一份小 CSV 上传，真实调用分类接口；
- 上传仓库自带的合成测试表单（``docs/vision_baseline/synthetic/synthetic_gov_form_001.png``，
  程序生成的虚构材料）做 OCR 解析，作为 AI 助手「材料包」演示一次带引用的问答；
- 任务、数据库、截图均由本机临时环境产生，不含内部任务历史与真实机关名。

前置：应用已启动（``bash start.sh`` 或 uvicorn），且默认数据目录指向公开版。
AI 助手问答截图需要主环境 OCR 可用；OCR 不可用时自动退回问候页截图。

用法::

    .venv/bin/python scripts/capture_public_preview.py \
        --base-url http://127.0.0.1:8000 \
        --out-dir outputs/screenshots_public

产出（宽 1600，JPEG q90）：
``01-login.jpg`` 登录页、``02-workbench.jpg`` 上传分类工作台、
``03-label-review.jpg`` 标签复核、``04-assistant.jpg`` AI 助手（带引用问答）、
``05-model.jpg`` 模型说明、``06-schedule.jpg`` 复核调度。
"""
from __future__ import annotations

import argparse
import csv
import os
import tempfile
import time
from pathlib import Path

import httpx
import openpyxl
from PIL import Image
from playwright.sync_api import Page, sync_playwright

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO_SOURCE = (
    PROJECT_ROOT / "data" / "gd_demo_public" / "数据集3：后续流入的匿名原始文件数据.xlsx"
)
SYNTHETIC_FORM = (
    PROJECT_ROOT / "docs" / "vision_baseline" / "synthetic" / "synthetic_gov_form_001.png"
)
SHOT_WIDTH = 1600
JPEG_QUALITY = 90
DEMO_ROWS = 12
ASSISTANT_QUESTION = "申请金额是多少？"
ASSISTANT_EXPECTED = "52,000"


def _shot(page: Page, path: Path) -> None:
    """截当前视口并轻量优化：2x 采样后缩到 SHOT_WIDTH，存 JPEG 控制仓库体积。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".raw.png")
    page.screenshot(path=str(tmp), full_page=False)
    with Image.open(tmp) as img:
        if img.width > SHOT_WIDTH:
            height = round(img.height * SHOT_WIDTH / img.width)
            img = img.resize((SHOT_WIDTH, height), Image.LANCZOS)
        img.convert("RGB").save(path, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    tmp.unlink()


def _set_viewport(page: Page, height: int) -> None:
    page.set_viewport_size({"width": 1440, "height": height})


def _write_demo_csv(target: Path) -> None:
    """从公开演示数据取几行，生成一份可上传的匿名 CSV。"""
    if not DEMO_SOURCE.is_file():
        raise FileNotFoundError(f"缺少公开演示数据：{DEMO_SOURCE}")
    wb = openpyxl.load_workbook(DEMO_SOURCE, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    with target.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(rows[0])
        for row in rows[1 : DEMO_ROWS + 1]:
            writer.writerow(row)


def _login(page: Page, base_url: str, username: str, password: str,
           shot_path: Path) -> None:
    _set_viewport(page, 900)
    page.goto(base_url, wait_until="domcontentloaded")
    page.wait_for_selector('input[placeholder="账号名或注册手机号"]', timeout=20000)
    page.wait_for_timeout(900)
    _shot(page, shot_path)
    page.fill('input[placeholder="账号名或注册手机号"]', username)
    page.fill('input[placeholder="请输入密码"]', password)
    page.click('button:has-text("登录")')
    page.wait_for_selector('nav button:has-text("上传分类")', timeout=20000)
    page.wait_for_timeout(1200)


def _nav(page: Page, label: str) -> None:
    page.locator("nav button", has_text=label).first.click()
    page.wait_for_timeout(1400)


def _submit_ocr_material(page: Page, base_url: str) -> str:
    """通过接口提交仓库自带合成表单做 OCR 解析，生成助手可问答的材料包。"""
    if not SYNTHETIC_FORM.is_file():
        raise FileNotFoundError(f"缺少合成测试表单：{SYNTHETIC_FORM}")
    token = page.evaluate("() => localStorage.getItem('civiclens_token')")
    if not token:
        raise RuntimeError("未读取到登录 token（localStorage civiclens_token）")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=base_url.rstrip("/"), trust_env=False, timeout=30) as client:
        with SYNTHETIC_FORM.open("rb") as fh:
            resp = client.post(
                "/api/tasks/ocr_parse",
                headers=headers,
                files={"files": (SYNTHETIC_FORM.name, fh, "image/png")},
            )
        resp.raise_for_status()
        task_id = resp.json()["task_id"]
        deadline = time.time() + 120
        while time.time() < deadline:
            data = client.get(f"/api/tasks/{task_id}", headers=headers).json()
            status = data.get("status")
            if status == "succeeded":
                return task_id
            if status == "failed":
                raise RuntimeError(f"OCR 解析失败：{str(data.get('error'))[:160]}")
            time.sleep(1.0)
    raise TimeoutError(f"OCR 解析超时：{task_id}")


def run(page: Page, base_url: str, username: str, password: str, out_dir: Path) -> None:
    _login(page, base_url, username, password, out_dir / "01-login.jpg")

    # 工作台：上传公开演示 CSV 并等待分类结果（真实接口，非静态摆拍）
    _set_viewport(page, 1080)
    with tempfile.TemporaryDirectory(prefix="civiclens-preview-") as tmp:
        demo_csv = Path(tmp) / "public_demo_materials.csv"
        _write_demo_csv(demo_csv)
        page.locator('input[type="file"]').first.set_input_files(str(demo_csv))
        page.wait_for_timeout(900)
        classify = page.locator('button', has_text="开始分类并生成 ZIP").first
        classify.click()
        page.wait_for_function(
            "document.body.innerText.includes('已完成分类')", timeout=30000
        )
        page.wait_for_timeout(1200)
        _shot(page, out_dir / "02-workbench.jpg")

    # 生成 AI 助手可问答的材料包（合成表单，无真实信息）
    material_ready = False
    try:
        task_id = _submit_ocr_material(page, base_url)
        print(f"OCR 合成材料解析完成：{task_id}")
        material_ready = True
    except Exception as exc:  # OCR 依赖缺失时退回问候页截图
        print(f"警告：跳过助手问答截图（{exc}），改为问候页")

    # 标签复核：默认读取公开数据 gd_demo_public/ 的候选样本
    _set_viewport(page, 1080)
    _nav(page, "标签复核")
    page.wait_for_function(
        "document.body.innerText.includes('基础样本（纠错）')", timeout=20000
    )
    page.wait_for_timeout(1200)
    _shot(page, out_dir / "03-label-review.jpg")

    # AI 助手：有材料包时演示一次带引用的问答，否则截问候页
    _set_viewport(page, 900)
    _nav(page, "AI 助手")
    page.wait_for_selector("textarea", timeout=20000)
    page.wait_for_timeout(1200)
    if material_ready:
        try:
            page.locator(f"text={SYNTHETIC_FORM.name}").first.click(timeout=15000)
            page.wait_for_timeout(800)
            textarea = page.locator("textarea").first
            textarea.fill(ASSISTANT_QUESTION)
            page.wait_for_timeout(400)
            textarea.press("Enter")
            page.wait_for_function(
                "() => document.body.innerText.includes('引用来源')"
                f" && document.body.innerText.includes('{ASSISTANT_EXPECTED}')",
                timeout=120000,
            )
            page.wait_for_timeout(1200)
        except Exception as exc:
            print(f"警告：助手问答截图失败（{exc}），改为问候页")
    _shot(page, out_dir / "04-assistant.jpg")

    # 模型说明：分类后端、主题判定词与部门规则
    _set_viewport(page, 900)
    _nav(page, "模型说明")
    page.wait_for_function(
        "document.body.innerText.includes('主题与判定关键词')", timeout=20000
    )
    page.wait_for_timeout(900)
    _shot(page, out_dir / "05-model.jpg")

    # 复核调度：S1/S2/S3 人工工时约束与优先级队列
    _nav(page, "复核调度")
    page.wait_for_function(
        "document.body.innerText.includes('复核优先级队列')", timeout=20000
    )
    page.wait_for_timeout(900)
    _shot(page, out_dir / "06-schedule.jpg")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default=os.environ.get("CITY_DEMO_USER", "admin"))
    parser.add_argument("--password", default=os.environ.get("CITY_DEMO_PASSWORD", "admin123"))
    parser.add_argument(
        "--out-dir", default=str(PROJECT_ROOT / "outputs" / "screenshots_public")
    )
    parser.add_argument("--browser-channel", default="chrome")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel=args.browser_channel or None,
            args=["--no-proxy-server"],
        )
        ctx = browser.new_context(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=2,
            locale="zh-CN",
            bypass_csp=True,
        )
        page = ctx.new_page()
        run(page, args.base_url, args.username, args.password, out_dir)
        ctx.close()
        browser.close()
    print(f"公开版预览截图写入 {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
