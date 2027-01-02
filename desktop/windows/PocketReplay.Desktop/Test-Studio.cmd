@echo off
setlocal
echo Testing ESPN studio playback inside PocketReplay Desktop. Please leave it open during the test.
echo This test uses a separate playback profile.
start "" /wait "%~dp0PocketReplay.exe" --test-studio
set "RESULT=%ERRORLEVEL%"
if exist "%LOCALAPPDATA%\PocketReplay\Desktop-0.7\Studio-test.txt" type "%LOCALAPPDATA%\PocketReplay\Desktop-0.7\Studio-test.txt"
echo.
echo PLAYING requires an advancing clock and increasing video frame count.
echo Exit code %RESULT% indicates whether the Windows test itself completed successfully.
pause
exit /b %RESULT%
