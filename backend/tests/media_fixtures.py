"""生成可重复的真实图片/短视频测试素材，不提交二进制文件、不调用模型。"""

import os
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw


def prepare_tools():
    """复用项目已安装的 FFmpeg，独立测试进程不依赖启动脚本的 PATH。"""
    if not shutil.which("ffmpeg"):
        root = Path(__file__).resolve().parents[2]
        binary = next((root / "data/tools/ffmpeg").glob("*/bin/ffmpeg.exe"), None)
        if binary:
            os.environ["PATH"] = str(binary.parent) + os.pathsep + os.environ.get("PATH", "")


def make_media(folder):
    prepare_tools()
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (960, 540), "#dfe8f2")
    draw = ImageDraw.Draw(image)
    draw.rectangle((64, 64, 896, 476), fill="#f8fafc")
    draw.rectangle((104, 112, 116, 412), fill="#3158c8")
    draw.text((148, 116), "EVERYTHING / MEDIA TEST", fill="#263550", font_size=30)
    draw.text((148, 180), "Keep the source. Connect the knowledge.", fill="#52617a", font_size=24)
    for index, height in enumerate((72, 148, 112, 188, 232)):
        x = 168 + index * 128
        draw.rectangle((x, 416 - height, x + 72, 416), fill="#5b7dc7")
    image.save(folder / "sample.png")
    image.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(folder / "second.png")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-loop", "1", "-i", str(folder / "sample.png"),
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "3", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(folder / "sample.mp4")],
        check=True, timeout=30, capture_output=True)
    return folder


if __name__ == "__main__":
    import sys

    make_media(sys.argv[1])
