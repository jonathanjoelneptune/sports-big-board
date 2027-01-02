@echo off
setlocal
echo Testing NBA Nightly Recap inside PocketReplay Desktop. Please leave it open during the test.
echo Each stream has up to 25 seconds. This test uses a separate playback profile.
start "" /wait "%~dp0PocketReplay.exe" --test-nba
set "RESULT=%ERRORLEVEL%"
if exist "%LOCALAPPDATA%\PocketReplay\Desktop-0.7\NBA-test.txt" type "%LOCALAPPDATA%\PocketReplay\Desktop-0.7\NBA-test.txt"
echo.
echo PLAYING requires an advancing episode clock. MISSING or STALLED means playback was not confirmed.
echo Exit code %RESULT% indicates whether the Windows test itself completed successfully.
pause
exit /b %RESULT%
