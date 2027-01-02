# Sports Big Board for Windows

Save [Start Sports Big Board.cmd](Start%20Sports%20Big%20Board.cmd) and double-click it in File Explorer. To upgrade the window placement feature, replace your old command file once. A shortcut to the same path will keep working.

The launcher opens [PocketReplay](https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/) in its own Microsoft Edge or Google Chrome window. It uses a separate browser profile under `%LOCALAPPDATA%\PocketReplay`. Reopen the player to get hosted interface updates. Playback starts muted and remembers the last audible volume in that profile.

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
