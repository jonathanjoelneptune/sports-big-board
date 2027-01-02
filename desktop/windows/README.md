# Sports Big Board for Windows

Open [Start Sports Big Board.cmd](Start%20Sports%20Big%20Board.cmd) on GitHub and choose **Download raw file**. Save it in a writable folder and double-click it in File Explorer. If you have an older launcher, replace the file in the same location once. Your existing shortcut will keep working.

The launcher opens [PocketReplay](https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/) in its own Microsoft Edge or Google Chrome window. It uses a separate browser profile under `%LOCALAPPDATA%\PocketReplay`. Reopen the player to get hosted interface updates. Playback starts muted and remembers the last audible volume in that profile.

## Automatic updates

Each launch checks the public GitHub copy of this command file on `main`. The check has a four-second network timeout. No Git installation, sign-in or background service is needed.

When a newer launcher is available, it checks the file path, length, Git blob ID and format, then compiles the new window helper. It replaces the command file in place, saves the previous version as `Start Sports Big Board.cmd.bak`, and opens the player with the new helper immediately. The shortcut and browser profile stay in place.

If GitHub is unreachable, the download is invalid, or the folder is read-only, the installed launcher still opens the player. The hosted player needs an internet connection for live data and video. Keep the launcher in your own writable folder and run it as a normal Windows user.

## Xeneon Edge

With one 2560 × 720 display connected in landscape mode, the launcher sizes the visible window to 1,280 pixels wide, using the available height above the taskbar. It chooses the right half if Windows restores the center of the window there. Otherwise it uses the left half. The window stays resizable.

To choose a side, right-click the command file and choose **Show more options → Send to → Desktop (create shortcut)**. In the shortcut's **Properties**, append a space and `left`, `right` or `free` after the closing quote in **Target**. Use `free` to keep the ordinary browser placement.

The launcher uses Windows PowerShell to measure the visible frame at the display's scale. It stops after placing the new window. If Windows restricts the helper, or the screen resolution doesn't uniquely identify a display, the browser opens normally. You can also move the player to the Edge and use **Windows + Left** or **Windows + Right**.

## Watching games

**Scores** and **Ticker** switch independently. Hide both for the largest picture. In **Scores** or **Games**, choose a league and select a playable matchup to start a queue for that league and date. Changing the filter or date alone keeps the current video playing.

Use the bar chart beside any game to open its box score, player and team stats, and plays. Games without a direct recap open stats when selected. Coverage varies by provider. Open the full board from the Games drawer for embedded videos and commentary.

| Key | Action |
| --- | --- |
| Space | Play or pause |
| Left / Right | Previous or next game |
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
