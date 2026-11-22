"""本地环境准备入口：优先复用现有浏览器，不向模型容器安装浏览器。"""

import subprocess
import sys

from wiki_app.integrations.link_preview import browser_executable


def main():
    if browser_executable():
        print("预览浏览器已准备，复用本机 Chrome/Edge。")
        return
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        from pathlib import Path

        exists = Path(playwright.chromium.executable_path).is_file()
    if not exists:
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
    print("预览浏览器已准备，使用 Chromium。")


if __name__ == "__main__":
    main()
