# -*- coding: utf-8 -*-
"""江风（Kawakaze）· 合体版无框原生启动器（替代 .vbs，避开 Win11 VBScript 告警）。

职责极简：
- 零控制台黑框、自带 kawakaze.ico 图标；
- 定位同目录 pet\\node_modules\\electron\\dist\\electron.exe 并拉起 pet\\unified.js；
- 后续改动 companion/*.py、core_daemon.py、pet/*.js 均实时热读，不再需要反复重打包 exe。
"""
import ctypes
import os
import subprocess
import sys


def _base_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _alert(msg):
    try:
        ctypes.windll.user32.MessageBoxW(0, str(msg), '江风启动失败', 0x10)
    except Exception:
        pass


def main():
    base = _base_dir()
    pet_dir = os.path.join(base, 'pet')
    electron_exe = os.path.join(
        pet_dir, 'node_modules', 'electron', 'dist', 'electron.exe')
    unified_js = os.path.join(pet_dir, 'unified.js')
    if not os.path.isfile(electron_exe):
        _alert('找不到 Electron 主程序：\n' + electron_exe)
        return 1
    if not os.path.isfile(unified_js):
        _alert('找不到合体入口文件：\n' + unified_js)
        return 1
    flags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
             | getattr(subprocess, 'DETACHED_PROCESS', 0))
    subprocess.Popen([electron_exe, unified_js], cwd=pet_dir, creationflags=flags)
    return 0


if __name__ == '__main__':
    sys.exit(main())
