"""
PyInstaller 打包脚本：python build.py

输出：dist/FormulaOCR/FormulaOCR.exe（Windows）
本文件由 AI 编写，详见 README 中的「AI 生成声明」。
"""

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SEP = ";" if os.name == "nt" else ":"


def main() -> int:
    os.chdir(ROOT)
    for d in ("build", "dist"):
        shutil.rmtree(d, ignore_errors=True)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onedir", "--windowed",
        "--name", "FormulaOCR",
        "--add-data", f"icon.png{SEP}.",
        # latex2mathml 运行时要读取包内的 unimathsymbols.txt，必须一并打包
        "--collect-data", "latex2mathml",
        "--exclude-module", "tkinter",
        "--exclude-module", "PyQt5",
        "--exclude-module", "PyQt6",
        "main.py",
    ]
    if os.path.exists("icon.ico"):
        cmd[cmd.index("main.py"):cmd.index("main.py")] = ["--icon", "icon.ico"]

    print(" ".join(cmd), "\n")
    code = subprocess.call(cmd)
    exe = os.path.join("dist", "FormulaOCR", "FormulaOCR.exe" if os.name == "nt" else "FormulaOCR")
    if code == 0 and os.path.exists(exe):
        print(f"\nBUILD SUCCESS: {exe}")
        return 0
    print(f"\nBUILD FAILED (exit code {code})")
    return code or 1


if __name__ == "__main__":
    sys.exit(main())
