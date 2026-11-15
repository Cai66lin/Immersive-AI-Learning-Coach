"""构造最新候选 Path；只读取配置，不改进程或系统环境。"""

import ntpath
import os
import re


WINDOWS_FALLBACKS = (
    r"C:\ffmpeg\bin", r"C:\Program Files\ffmpeg\bin",
    r"C:\Program Files (x86)\ffmpeg\bin", r"C:\tools\ffmpeg\bin",
    r"C:\ProgramData\chocolatey\bin",
)
_REFERENCE = re.compile(r"%([^%]+)%")
_BUILTINS = {"systemroot", "windir", "userprofile", "appdata", "localappdata", "programfiles",
             "programfiles(x86)", "programdata", "commonprogramfiles", "commonprogramfiles(x86)",
             "homedrive", "homepath", "username", "computername", "temp", "tmp"}


class PathReadError(RuntimeError):
    pass


def merge_path(value, additional=(), windows=None):
    windows = os.name == "nt" if windows is None else windows
    separator = ";" if windows else os.pathsep
    unique, seen = [], set()
    for entry in [*value.split(separator), *additional]:
        entry = entry.strip().strip('"')
        if not entry:
            continue
        key = ntpath.normcase(ntpath.normpath(entry)) if windows else os.path.normpath(entry)
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return separator.join(unique)


def build_windows_path(system, user, base=None):
    system = {key.lower(): value for key, value in system.items()}
    user = {key.lower(): value for key, value in user.items()}
    values = {key.lower(): value for key, value in (base or {}).items() if key.lower() in _BUILTINS}
    values.update(system)
    values.update(user)
    values.pop("path", None)

    def expand(text, stack=()):
        def replacement(match):
            key = match.group(1).lower()
            if key == "path" or key in stack or key not in values:
                raise PathReadError(f"Path 变量引用无法可靠展开：{match.group(0)}")
            return expand(values[key], (*stack, key))
        if not isinstance(text, str):
            raise PathReadError("Path 或其引用变量不是字符串")
        return _REFERENCE.sub(replacement, text)

    return merge_path(";".join(expand(mapping.get("path", "")) for mapping in (system, user)), windows=True)


def read_windows_path():
    """HKCU 属于实际后端身份；按需读取引用，不枚举或输出其他变量。"""
    import winreg
    from contextlib import ExitStack

    try:
        with ExitStack() as stack:
            system_key = stack.enter_context(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", access=winreg.KEY_READ))
            try:
                user_key = stack.enter_context(winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", access=winreg.KEY_READ))
            except FileNotFoundError:
                user_key = None

            def read(key, name):
                if key is None:
                    return None
                try:
                    value, kind = winreg.QueryValueEx(key, name)
                except FileNotFoundError:
                    return None
                if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                    raise PathReadError(f"Path 引用的配置类型无效：{name}")
                return value

            system, user = {}, {}
            pending, visited = ["Path"], set()
            while pending:
                name = pending.pop()
                key = name.lower()
                if key in visited:
                    continue
                visited.add(key)
                for registry, mapping in ((system_key, system), (user_key, user)):
                    value = read(registry, name)
                    if value is not None:
                        mapping[name] = value
                        pending.extend(_REFERENCE.findall(value))
            return build_windows_path(system, user, os.environ)
    except OSError as error:
        raise PathReadError(f"无法读取当前后端用户的系统／用户 Path：{error}") from error


def candidate_path():
    if os.name != "nt":
        return merge_path(os.environ.get("PATH", ""))
    return merge_path(read_windows_path(), WINDOWS_FALLBACKS, windows=True)
