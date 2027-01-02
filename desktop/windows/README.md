# Sports Big Board for Windows

## PocketReplay Desktop

Double-click [Start-PocketReplay.cmd](../../Start-PocketReplay.cmd) in the repository root. If you do not use Git, open that file on GitHub and select **Download raw file**. The launcher works on its own. Keep it wherever you prefer and launch it as a normal Windows user.

It checks GitHub for the newest PocketReplay Desktop x64 release, including previews. It verifies the ZIP and release checksum, extracts the files and opens **PocketReplay.exe**. There is no manual ZIP or build step. On subsequent launches it reuses the installed copy unless a newer release is available. If GitHub is unavailable, it opens the last verified copy. The first installation and streaming require internet access.

The launcher and Desktop share the update folder under %LOCALAPPDATA%\PocketReplay\Desktop-0.7 and retain your player profile. Keep using the same shortcut. For the Xeneon Edge, append `left`, `right` or `free` to the shortcut target to choose placement.

The [Desktop preview](PocketReplay.Desktop/README.md) is unsigned and requires 64-bit Windows, .NET Framework 4.8 and Microsoft Edge WebView2. [Manual release downloads](https://github.com/jonathanjoelneptune/sports-big-board/releases?q=PocketReplay) remain available.

### Publishing a Desktop build

If you change the shared updater, run `python desktop/windows/sync_launcher.py` to refresh the standalone command file. Update the version in `PocketReplay.Desktop.csproj`, the manifest and the Desktop README together. The app URL and window title use the assembly version. Make sure the hosted player accepts the new Desktop version. Push the Desktop changes to `main`. The [Windows workflow](../../.github/workflows/pocketreplay-desktop.yml) tests the build, then publishes the ZIP and its SHA-256 checksum under a versioned pre-release. It leaves existing releases intact. If a network outage interrupts the playback check, rerun the failed job after service returns.

## Classic launcher

Open [Start Sports Big Board.cmd](Start%20Sports%20Big%20Board.cmd) on GitHub and choose **Download raw file**. Save it in a writable folder and double-click it in File Explorer. If you have an older launcher, replace the file in the same location once. Your existing shortcut will keep working.

The launcher opens [PocketReplay](https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/) in its own Microsoft Edge or Google Chrome window. It uses a separate browser profile under `%LOCALAPPDATA%\PocketReplay`. Reopen the player to get hosted interface updates. Playback starts muted and remembers the last audible volume in that profile.

## Automatic updates for the classic launcher

Each launch checks the public GitHub copy of this command file on `main`. The check has a four-second network timeout. No Git installation, sign-in or background service is needed.

When a newer launcher is available, it checks the file path, length, Git blob ID and format, then compiles the new window helper. It replaces the command file in place, saves the previous version as `Start Sports Big Board.cmd.bak`, and opens the player with the new helper immediately. The shortcut and browser profile stay in place.

If GitHub is unreachable, the download is invalid, or the folder is read-only, the installed launcher still opens the player. The hosted player needs an internet connection for live data and video. Keep the launcher in your own writable folder and run it as a normal Windows user.

## Xeneon Edge

With one 2560 × 720 display connected in landscape mode, the launcher sizes the visible window to 1,280 pixels wide, using the available height above the taskbar. It chooses the right half if Windows restores the center of the window there. Otherwise it uses the left half. The window stays resizable.

To choose a side, right-click the command file and choose **Show more options → Send to → Desktop (create shortcut)**. In the shortcut's **Properties**, append a space and `left`, `right` or `free` after the closing quote in **Target**. Use `free` to keep the ordinary browser placement.

The launcher uses Windows PowerShell to measure the visible frame at the display's scale. It stops after placing the new window. If Windows restricts the helper, or the screen resolution doesn't uniquely identify a display, the browser opens normally. You can also move the player to the Edge and use **Windows + Left** or **Windows + Right**.

## Watching games

**Scores** and **Ticker** switch independently. Hide both for the largest picture. In **Scores** or **Games**, choose a league and select a playable matchup to start a queue for that league and date. Changing the filter or date alone keeps the current video playing.

During playback, scores and controls fade independently after 1.2 seconds. Hover over a bar to keep it open. Move to the top for scores or the bottom for controls. On embedded video, tap the thin handles above and below the picture. Press **Tab** to bring back the controls with the keyboard. The ticker stays visible until you turn it off.

Use the bar chart beside any game to open its box score, player and team stats, and plays. Coverage varies by provider. **Shows** opens studio programs, commentary and top plays in PocketReplay. Select **Return to game** to resume the paused recap. The player skips watched items automatically. Select a watched item to replay it.

PocketReplay automatically chooses the matching NBA Nightly Recap chapter for a final NBA game when available. This works at startup, from a score and as the queue advances. **Regular recap** switches to the same game's standard video. PocketReplay also tries that video if the chapter cannot start. Select **Nightly** or **Gold** to watch just the chapter outside the queue. **Gold** marks verified playback and narration.

Open **Games** or press **B** to view the box score while Nightly keeps playing. PocketReplay places the panel beside the video or below it on a narrow screen. Press **B** again to close the box score.

## Watching the original show

Open **Shows → NBA Nightly**. Expand a date to watch the full NBA Nightly Recap or jump to a game's timestamp. Selecting a game here queues the remaining chapters in broadcast order. In the full episode, the ribbon highlights the current game and **B** opens its box score. Between mapped games the highlight and **B** clear. Use **S** for scores and **T** for the ticker.

If the embedded video stalls, **Retry show** loads the same episode and chapter again in the existing player. **Try alternate player** uses [YouTube’s privacy-enhanced embed](https://support.google.com/youtube/answer/171780). It is only available when embedding is allowed.

If YouTube is ready but remains idle, PocketReplay sends one more Play request. It leaves a buffering player alone. When a show stalls, choose **Copy details** to copy a snapshot of the episode ID, chapter, player state, time and reported loading progress. Nothing is sent automatically. The report covers the embedded player only. For the separate show window, right-click the YouTube video and select **Stats for nerds** to check **Buffer Health**.

**Show window** uses the normal YouTube watch page in a separate browser window. Turn it on before choosing an episode to use this mode for the session. Rows marked **YouTube window** open there directly. If the browser blocks the window, allow pop-ups for PocketReplay and select **Open show window**. PocketReplay requests the same position and size as the player, including its half of the Xeneon Edge. Your browser controls actual placement.

The watch page uses YouTube's controls and may require a click to play. It starts at the chosen timestamp and can continue past the end of a game. PocketReplay cannot read the watch page's progress, so a handoff never marks a show watched. Close the window with **Alt + F4** to return to PocketReplay, then select **Return to game** to resume your game.

## Watching while gaming

The launcher tries Edge first and uses Chrome if Edge is unavailable. Browser profiles keep their own volume and watch history. For a quick comparison, leave PocketReplay visible on the second screen and put the game in focus for 15–30 seconds during one recap. Come back and open **Games**. The last background sample reports how many frames the browser dropped. The sample needs at least 100 frames of the same direct video. Embedded players keep their own counters private.

If playback slows down while gaming, try turning off [PC gaming boost](https://www.microsoft.com/en-us/edge/features/pc-gaming-boost) in the launcher's separate Edge profile. Press **Windows + R** and run the following command.

```text
msedge.exe --user-data-dir="%LOCALAPPDATA%\PocketReplay\msedge" edge://settings/system
```

In **System and performance → Performance**, turn off **Enable PC gaming boost** if available. Compare the same recap under the same game conditions. Restore the setting if it doesn't help. The launcher leaves these settings alone.

| Key | Action |
| --- | --- |
| Space | Play or pause |
| Left / Right | Previous or next game or show |
| Up / Down | Change volume by 5 percentage points |
| M | Mute or restore the previous level |
| S | Toggle score ribbon |
| T | Toggle news ticker |
| G | Open or close Games |
| B | Open stats for the playing game |
| Esc | Close the top drawer |
| F | Toggle fullscreen |

## Publishing launcher changes

Keep the batch loader through `::WindowHelper` unchanged. Change the C# helper below it and increase its three-part `Release` version for each launcher release. Save the file as ASCII with Windows line endings and keep the end marker. Older and same-version files are ignored. To roll back, publish the previous working helper with a higher version. Updates trust the GitHub repository and HTTPS connection. The blob ID verifies transfer integrity.

Run `python cloud/github-pages/test_windows_launcher.py` on Windows before publishing. The test uses a temporary copy with simulated GitHub responses and records the launch arguments without opening a real browser.
