"""轻盾管家 LiteGuard · 免安装绿色版（Portable）一键打包脚本

用法：
    pip install -r requirements.txt pyinstaller
    python build_portable.py

输出：
    dist/LiteGuard/LiteGuard.exe          （免安装绿色目录，解压即用）
    dist/LiteGuard-v<ver>-Portable-win64.zip （可直接上传 GitHub Releases）
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from config import APP_VERSION  # noqa: E402


def build() -> int:
    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"
    app_out = dist_dir / "LiteGuard"
    icon_file = ROOT / "assets" / "liteguard.ico"

    if app_out.exists():
        shutil.rmtree(app_out, ignore_errors=True)
    if build_dir.exists():
        shutil.rmtree(build_dir, ignore_errors=True)

    # 剔除 PySide6 中未使用的大型模块（WebEngine/3D/Qml/Multimedia 等），显著压缩体积
    excluded_modules = [
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebChannel",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtBluetooth",
        "PySide6.QtNfc",
        "PySide6.QtPositioning",
        "PySide6.QtSensors",
        "PySide6.QtSerialPort",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "PySide6.QtXml",
        "PySide6.QtDesigner",
        "PySide6.QtHelp",
        "PySide6.QtOpenGLWidgets",
        "tkinter",
        "unittest",
        "pydoc",
        "doctest",
    ]

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "LiteGuard",
        "--add-data",
        f"{ROOT / 'assets'}{os.pathsep}assets",
    ]
    if icon_file.exists():
        cmd += ["--icon", str(icon_file)]
    for mod in excluded_modules:
        cmd += ["--exclude-module", mod]
    cmd.append(str(ROOT / "main.py"))

    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        print(f"PyInstaller failed with exit code {res.returncode}")
        return res.returncode

    # 拷贝用户阅读文件与一键管理员启动脚本到绿色目录根目录
    for doc_name in ("README.md", "LICENSE"):
        src = ROOT / doc_name
        if src.exists():
            shutil.copy2(src, app_out / doc_name)

    admin_bat = app_out / "以管理员身份运行轻盾管家.bat"
    admin_bat.write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "powershell -NoProfile -Command \"Start-Process -FilePath '%~dp0LiteGuard.exe' -Verb RunAs\"\r\n",
        encoding="utf-8",
    )

    # 清理 _internal 中 PySide6 残余大体积未用翻译包/无关插件以进一步瘦身
    internal_dir = app_out / "_internal"
    if internal_dir.exists():
        for rel in (
            Path("PySide6") / "translations",
            Path("PySide6") / "qml",
        ):
            p = internal_dir / rel
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)

    # 打包成标准 zip 免安装分发包
    zip_name = f"LiteGuard-v{APP_VERSION}-Portable-win64.zip"
    zip_path = dist_dir / zip_name
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(app_out.rglob("*")):
            if file_path.is_file():
                arcname = Path("LiteGuard") / file_path.relative_to(app_out)
                zf.write(file_path, arcname)

    dir_mb = sum(f.stat().st_size for f in app_out.rglob("*") if f.is_file()) / (1024 * 1024)
    zip_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"\n[OK] Portable build ready:")
    print(f"  Folder : {app_out} ({dir_mb:.1f} MB)")
    print(f"  Archive: {zip_path} ({zip_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
