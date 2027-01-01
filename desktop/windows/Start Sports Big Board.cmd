@echo off
setlocal DisableDelayedExpansion
set "PLAYER=https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/"
set "APPDATA_DIR=%LOCALAPPDATA%\PocketReplay"

for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if exist "%%~D\Microsoft\Edge\Application\msedge.exe" (
        start "" "%%~D\Microsoft\Edge\Application\msedge.exe" --no-first-run --no-default-browser-check --user-data-dir="%APPDATA_DIR%\msedge" --app="%PLAYER%"
        if not errorlevel 1 exit /b 0
    )
)
for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if exist "%%~D\Google\Chrome\Application\chrome.exe" (
        start "" "%%~D\Google\Chrome\Application\chrome.exe" --no-first-run --no-default-browser-check --user-data-dir="%APPDATA_DIR%\chrome" --app="%PLAYER%"
        if not errorlevel 1 exit /b 0
    )
)

echo Could not start Microsoft Edge or Google Chrome.
echo You can open the sports player in a browser at
echo %PLAYER%
pause
exit /b 1
