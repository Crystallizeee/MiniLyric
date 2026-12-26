@echo off
py -m pip install -r requirements.txt pyinstaller
py -m PyInstaller --onefile --noconsole --name MiniLyric --collect-all winrt --add-data "..\desktop\lrc_parser.py;." --add-data "..\desktop\lyrics_service.py;." app.py
echo.
echo Build selesai! Hasilnya ada di dist\MiniLyric.exe
pause
