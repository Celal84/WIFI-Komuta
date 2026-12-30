@echo off
chcp 65001 >nul
cd /d "%~dp0"
"agent\.venv\Scripts\python.exe" "agent\server.py" --durdur
echo Windows acilisinda baslamasin isterseniz: uygulamada Ayarlar - Windows ile baslat.
timeout /t 5 >nul
