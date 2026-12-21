"""Windows 剪贴板富文本写入（CF_HTML），用于半自动发布的「一键复制正文」。"""
from __future__ import annotations

import ctypes
import subprocess
import sys

# 注意：不能在模块顶层导入 ctypes.wintypes。
# 该模块在 Linux 容器中没有 wintypes，导入即失败；publisher 模块级导入本文件，
# 会让整个后端在容器里无法启动。Windows 专属 API 全部延迟到函数内部调用。

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def _cf_html_document(fragment: str) -> bytes:
    header_tpl = (
        "Version:0.9\r\n"
        "StartHTML:{sh:010d}\r\n"
        "EndHTML:{eh:010d}\r\n"
        "StartFragment:{sf:010d}\r\n"
        "EndFragment:{ef:010d}\r\n"
    )
    pre = "<html><body>\r\n<!--StartFragment-->"
    post = "<!--EndFragment-->\r\n</body></html>"
    # 头部长度固定为 10 位数字，先按占位计算
    sh = len(header_tpl.format(sh=0, eh=0, sf=0, ef=0).encode("utf-8"))
    sf = sh + len(pre.encode("utf-8"))
    ef = sf + len(fragment.encode("utf-8"))
    eh = ef + len(post.encode("utf-8"))
    header = header_tpl.format(sh=sh, eh=eh, sf=sf, ef=ef)
    return (header + pre + fragment + post).encode("utf-8")


def clipboard_available() -> bool:
    """当前环境是否支持富文本剪贴板写入（仅 Windows 原生桌面会话支持）。"""
    return sys.platform == "win32"


def set_html_clipboard(fragment: str, plain_text: str = "") -> bool:
    """把 HTML 片段写入剪贴板，返回是否成功。"""
    if not clipboard_available():
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard(None)
        user32.EmptyClipboard()

        data = _cf_html_document(fragment)
        fmt = user32.RegisterClipboardFormatW("HTML Format")
        size = len(data) + 1
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        ptr = kernel32.GlobalLock(h)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(fmt, h)

        if plain_text:
            text_bytes = (plain_text + "\0").encode("utf-16-le")
            h2 = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(text_bytes))
            p2 = kernel32.GlobalLock(h2)
            ctypes.memmove(p2, text_bytes, len(text_bytes))
            kernel32.GlobalUnlock(h2)
            user32.SetClipboardData(CF_UNICODETEXT, h2)

        user32.CloseClipboard()
        return True
    except Exception:
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Set-Clipboard", "-Value", plain_text],
                capture_output=True, timeout=10,
            )
            return bool(plain_text)
        except Exception:
            return False
