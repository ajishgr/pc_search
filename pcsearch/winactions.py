"""All Windows-specific behaviour lives here."""
import os
import subprocess
import sys

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "PCSearch"


def open_path(path):
    os.startfile(path)


def reveal_in_explorer(path):
    """Open Explorer with `path` selected; fall back to the nearest existing parent."""
    path = os.path.normpath(path)
    if os.path.exists(path):
        # Explorer wants the whole argument as one string: /select,"C:\a b\c.txt"
        subprocess.Popen(f'explorer /select,"{path}"')
        return
    parent = os.path.dirname(path)
    while parent and not os.path.isdir(parent):
        new = os.path.dirname(parent)
        if new == parent:
            break
        parent = new
    if parent and os.path.isdir(parent):
        os.startfile(parent)
    else:
        raise FileNotFoundError(path)


def startup_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    script = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "run.py"))
    return f'"{exe}" "{script}" --minimized'


def is_start_with_windows():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, _RUN_NAME)
            return True
    except OSError:
        return False


def set_start_with_windows(enabled):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, _RUN_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(k, _RUN_NAME)
            except FileNotFoundError:
                pass
