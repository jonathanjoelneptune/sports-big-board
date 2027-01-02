# PocketReplay Desktop 1.4.0

This Windows x64 preview runs alongside Start Sports Big Board.cmd. Extract the entire ZIP to a writable folder and open **PocketReplay.exe**. Keep the runtimes folder and DLLs beside the executable. This preview is unsigned. It uses the Windows .NET Framework 4.8 and [Microsoft Edge WebView2 Evergreen Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download).

The main player loads the hosted PocketReplay interface. The executable and settings are separate from the classic launcher. Reopening loads hosted UI updates. Playback history, volume and player preferences stay in the existing profile under %LOCALAPPDATA%\PocketReplay\Desktop-0.7.

## Automatic updates

You can launch from the repository by double-clicking [Start-PocketReplay.cmd](https://github.com/jonathanjoelneptune/sports-big-board/blob/main/Start-PocketReplay.cmd). The launcher downloads the current verified Windows package and opens it. You can also keep using an existing shortcut to Desktop 0.7.2 or later. Open the player normally. Running as administrator disables automatic updates. Future launches use the same shortcut and preserve your left, right or free placement option.

On launch, PocketReplay checks the public Sports Big Board GitHub releases for a newer Windows x64 Desktop build, including previews. The check waits about four seconds. If GitHub is unreachable or a download fails, the installed player opens. Live scores and streaming still need internet access.

A new ZIP must match both GitHub's SHA-256 digest and the release checksum. The app checks its files, version and startup in a separate folder before switching. Your original executable stays in place. It starts the verified copy under %LOCALAPPDATA%\PocketReplay\Desktop-0.7\Updates. Hover over the taskbar icon to see the running version in the window title. The previous verified copy remains available if the active files become damaged.

The ZIP checks detect damaged or mismatched files. Desktop currently trusts the GitHub repository and does not have a Windows publisher signature.

## PocketReplay TV

Desktop 1.4 opens in PocketReplay TV for continuous playback. Press **V** or select **Games → TV → Play TV** to return to TV after watching individual games. The TV tab also contains favorite teams and Watch later. Select the settings icon in the same drawer for playback, Windows and ticker options. Hover at the right edge of the picture to preview a box score. Press **B** to keep it open.

See [the player guide](../README.md#pocketreplay-tv-and-player-controls) for resume, queue order, shortcuts, bookmarks and recovery.

## Immersive window

Desktop opens without a title bar. Move the pointer to either upper corner or tap the corner to reveal the native window controls. The top center still shows scores. If the ribbon is open, use the very top of a corner so the calendar and team buttons remain usable. Close any open drawer first.

- Drag **Move** at the upper left to reposition the window. Use the window edges to resize.
- Use the upper-right buttons to minimize, maximize or restore, and close. The buttons disappear about half a second after the pointer leaves. Touch gets three seconds to choose.
- Press **F10** to focus the window buttons, **Tab** to move between them and **Esc** to dismiss. **Alt + F4** still closes PocketReplay.

The window keeps its selected Xeneon Edge footprint when controls appear. During YouTube sign-in the native account strip takes priority.

## Windows controls

The desktop settings appear in the player’s options. Select **Left**, **Right** or **Full** to use one half or the full working area of a single 2560 × 720 Xeneon Edge. The player compensates for the invisible resize border and reapplies the selected layout after sleep or a monitor change. A minimized window stays minimized. **Free** leaves placement to Windows. **Auto** uses the launch shortcut or picks a half by default. The player stores your choice in its profile. Choose always on top separately.

Gaming mode requests responsive scheduling for the PocketReplay window thread where Windows supports it. It leaves system power plans, games and browser process priorities alone. Video smoothness still depends on available GPU capacity and the stream.

Enable global shortcuts to control the player while another app has focus. Hold **Ctrl + Alt** and press one of these keys.

| Key | Action |
| --- | --- |
| Space | Play or pause |
| Left or Right | Previous or next item |
| J | Replay the last 10 seconds |
| Up or Down | Change PocketReplay volume by five percentage points |
| M | Mute or restore volume |

If another app owns a combination, the settings panel lists it. Disable and re-enable shortcuts to retry. PocketReplay releases its shortcuts on exit, during sign-in and when YouTube’s Watch page takes over. The Watch page uses YouTube’s own controls.

## Watch the actual show

Select **Shows → ESPN** for recent studio segments from programs such as First Take and Get Up! when available. Opening ESPN requests four news feeds from ESPN. The player lists desktop segments marked for syndication, checks their availability dates, and plays them from ESPN's media host using PocketReplay controls. These are segments, not necessarily full shows. Availability can change. If a video fails, Retry checks for the same segment again.

Choose **Shows → NBA Nightly**, expand a date, then select the full broadcast or a game. The playback selector is in the upper-right corner of Shows. PocketReplay remembers Auto, In-app player or Watch page between launches. The NBA Direct video option applies temporarily. ESPN always plays direct video.

| Mode | Behavior |
| --- | --- |
| Auto | Plays allowed shows in the embedded player. Episodes flagged as requiring YouTube open the official page inside the same window. |
| In-app player | Uses the YouTube player with the PocketReplay transport below it. Select Watch page if a show stalls. |
| Watch page | Opens the exact episode inside a second WebView2 control in the video area. YouTube supplies the controls, branding and ads. Click its Play button if needed. |
| Direct video | Checks the NBA daily listing for a verified MP4 or WebM matching the full episode. If none exists the menu stays open with a message. Select another mode to continue. |

Use **Return to game** to resume the game. On the Watch page, the chapter starts at the selected timestamp and can continue into the next game. The app mutes and hides the page while a drawer is open. Time can continue to advance. This mode never marks an episode as watched. External windows and downloads are disabled.

## Try YouTube sign-in

1. In **Shows → NBA Nightly**, select **Watch page** and open an episode.
2. Click **Sign in** on YouTube. If PocketReplay asks whether to continue, select **Continue**.
3. The account page uses the same window. Check that the Windows strip above the page shows **https://accounts.google.com** before entering Google credentials. PocketReplay reopens your episode when YouTube sends you to its home page or a recognized feed. If you see a blocked link message after signing in, choose **Back to video** and check whether your account appears on the Watch page before signing in again.

This is an experiment with YouTube’s own website. [Google can decline sign-in from embedded browsers](https://support.google.com/accounts/answer/7675428). If Google declines, the page stays visible. If PocketReplay blocks a link outside its allowed destinations, the Windows strip identifies that separately. Signing in cannot change a publisher’s embedding restrictions.

WebView2 uses the existing local profile across restarts. If Google keeps you signed in, reopen the same episode with **Watch page** to check. The embedded player may have a different session. PocketReplay does not request access to your Google account, read cookies, save passwords, or transfer sign-in links to the hosted interface. The separate diagnostic playback tests do not allow account sign-in.

## Check playback

Close the preview and open **Test-Studio.cmd** to play the first available ESPN segment in a test profile. The report at %LOCALAPPDATA%\PocketReplay\Desktop-0.7\Studio-test.txt records PLAYING only when the selected video advances at least two seconds and frame counts increase in the same window. NOT CONFIRMED means the video or listing was unavailable or playback could not be verified.

Open **Test-NBA.cmd** from the extracted folder. This runs in a separate test profile and uses the same native player. Leave it open until it finishes. It checks December 12, 2026 with all three methods and December 31, 2026 with Auto. The December 31 listing disallows embedding. The test requires the catalog to still include both episodes. No game recap can count as a pass.

- **PLAYING** requires two progressing samples of the expected duration. This checks startup, not continuous playback of the whole episode.
- **MISSING** means there is no matching stream or listing.
- **STALLED** means the test did not confirm progress within its deadline. A required Play click, ad, connection issue or publisher restriction can cause this result.
- **FAILED SHELL** indicates a window, setup or routing check needs attention.

The test reads media time and duration on the official page. It does not press Play there, bypass restrictions, read cookies or extract media. The local summary is saved in %LOCALAPPDATA%\PocketReplay\Desktop-0.7\NBA-test.txt. The test does not upload the report.

## Build

From this folder with the .NET 8 SDK or newer, run `dotnet restore --locked-mode` and `dotnet build -c Release --no-restore`. Output is under bin/Release/net48. Include WebView2-LICENSE.txt, WebView2-NOTICE.txt, runtimes and all assemblies in the package. Place Test-NBA.cmd, Test-Studio.cmd and this guide alongside the EXE. Run `PocketReplay.exe --self-test` to check placement, shortcut conflicts, settings and routing. A successful probe exit indicates the Windows checks ran. Use the individual results for stream availability.
