"""Windows'a özgü işler: bildirim ve oturum açılışında başlatma (yalnızca geçerli kullanıcı)."""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

IS_WIN = sys.platform == "win32"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "EX20vAgKontrol"
SERVER = Path(__file__).resolve().parent / "server.py"

# Metin ortam değişkeniyle verilir; cihaz adları PowerShell kodu olarak yorumlanamaz.
_TOAST = r"""
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:EX20V_TOAST)))
$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show((New-Object Windows.UI.Notifications.ToastNotification $x))
"""


def toast_xml(title: str, body: str, url: str) -> str:
    clean = lambda s: escape("".join(c for c in s if c.isprintable())[:200], {'"': "&quot;"})  # noqa: E731
    return (f'<toast activationType="protocol" launch="{clean(url)}"><visual><binding template="ToastGeneric">'
            f"<text>{clean(title)}</text><text>{clean(body)}</text>"
            f'<text placement="attribution">Ağ Nöbetçisi</text></binding></visual></toast>')


def notify(title: str, body: str, url: str) -> bool:
    if not IS_WIN:
        return False
    env = {**os.environ, "EX20V_TOAST": base64.b64encode(toast_xml(title, body, url).encode()).decode()}
    code = base64.b64encode(_TOAST.encode("utf-16-le")).decode()
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", code], env=env,
                              capture_output=True, timeout=30, creationflags=0x08000000).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _command() -> str:
    exe = Path(sys.executable).with_name("pythonw.exe")
    return f'"{exe if exe.exists() else sys.executable}" "{SERVER}" --arka-plan'


def autostart() -> bool:
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0] == _command()
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, _command())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass
