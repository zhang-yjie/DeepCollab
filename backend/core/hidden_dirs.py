"""工作区 .deepcollab 目录的隐藏属性（Windows）。

Windows 资源管理器和 `dir` 默认不列出带 FILE_ATTRIBUTE_HIDDEN 的目录；Unix 上
以点开头的名字本身即隐藏，无需额外处理。设置失败只影响可见性，不影响读写
（Python 的 os / open 无视隐藏属性）。
"""

import os

META_DIR_NAME = ".deepcollab"
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

_done: set = set()
_k32 = None


def _kernel32():
    global _k32
    if _k32 is None:
        import ctypes

        k32 = ctypes.windll.kernel32
        k32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
        k32.GetFileAttributesW.restype = ctypes.c_uint32
        k32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        k32.SetFileAttributesW.restype = ctypes.c_int
        _k32 = k32
    return _k32


def hide_dir(directory: str) -> bool:
    """给已存在的目录追加隐藏属性；已隐藏直接返回 True。非 Windows 或失败返回 False。"""
    if os.name != "nt":
        return False
    key = os.path.normcase(os.path.abspath(str(directory or "")))
    if not key:
        return False
    if key in _done:
        return True
    try:
        if not os.path.isdir(key):
            return False
        k32 = _kernel32()
        attrs = k32.GetFileAttributesW(key)
        if attrs == INVALID_FILE_ATTRIBUTES:
            return False
        if not attrs & FILE_ATTRIBUTE_HIDDEN:
            if not k32.SetFileAttributesW(key, (attrs & ~FILE_ATTRIBUTE_NORMAL) | FILE_ATTRIBUTE_HIDDEN):
                return False
        _done.add(key)
        return True
    except Exception:
        return False


def hide_meta_dir(path) -> bool:
    """从 path（文件或目录）向上找到 .deepcollab 目录并设为隐藏，找不到返回 False。

    只给 .deepcollab 顶层设隐藏（资源管理器隐藏了顶层，子项自然不显示）；
    用户主目录的 ~/.deepcollab（全局记忆）按同一规则处理。
    """
    if os.name != "nt":
        return False
    raw = str(path or "").strip()
    if not raw:
        return False
    try:
        cur = os.path.abspath(raw)
        if not os.path.isdir(cur):
            cur = os.path.dirname(cur)
        while cur:
            if os.path.basename(cur).lower() == META_DIR_NAME and os.path.isdir(cur):
                return hide_dir(cur)
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    except Exception:
        return False
    return False
