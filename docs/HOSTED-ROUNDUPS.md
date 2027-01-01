# Hosted shows and Gold chapters

Open **Roundups** next to the score filters. **Daily** follows the game date. **Weekly** includes programs published in the seven days ending on the selected date and episodes with a matching chapter on that game date. **Recent shows** lists the latest available programs in that category. A YouTube link starts at the publisher's timestamp. YouTube controls where external playback ends.

| Program | Source | What the board can use |
|---|---|---|
| NBA Nightly Recap | [NBA](https://www.youtube.com/@NBA) | Full episode and matched final games. Three starter episodes are link-only after embed refusals. |
| NFL PrimeTime | [NFL on ESPN](https://www.youtube.com/@ESPNNFL) | Weekly episode and bounded matchups in the same NFL season and week. |
| SportsCenter with Scott Van Pelt | [ESPN](https://www.youtube.com/@espn) and [NFL on ESPN](https://www.youtube.com/@ESPNNFL) | Official uploads with publisher chapters and a known game day, NFL week or corroborated overnight NFL slate. |
| Existing Silver recaps | Pinned league and network channels | The full program remains Silver. Each timed matchup needs its own review. |
| Boomer’s 3 Fastest Minutes | [NFL on ESPN](https://www.youtube.com/@ESPNNFL) | Standalone episodes. A rapid montage alone cannot establish a complete individual game recap. |

The server checks three official upload playlists approximately hourly, up to 50 recent uploads each. It batches metadata verification and caps the worker at 96 provider requests per Pacific day. The worker pauses under pressure or provider cooldowns. It makes no search requests. It keeps up to 40 provider records and drops provider results from display after seven days without confirmation. Six starter entries can supply links before their first provider check. SVP episodes require live publisher verification. A later private or unavailable result supersedes a starter entry.

The board stores metadata and review decisions. Video stays with the publisher. A game must be final and unambiguous. The next publisher timestamp defines its end, even for a press conference or other non-game segment. Missing stops, repeated matchups, schedule ambiguity, and contradictory completion signals disqualify a chapter. A full show never fills an individual game's recap slot. An embed failure falls back to other eligible media.

The worker also reads up to 12 eligible Silver programs from the previous 35 calendar days. It verifies the video ID, channel, title, availability and chapter list with the publisher. It does not change the original Silver records or duplicate video files. Videos with no trustworthy timestamps stay whole. An undated NFL on ESPN show needs at least two distinct bounded matchups that match the same final slate within one day of publication. The two reviewed Week 16 airings have pinned game dates. The Giants and Lions highlights stop at the start of the analyst segment. Unlisted episodes are excluded.

## Review a chapter on this device

Choose **Review** next to a matchup when available. Watch the full segment in the official player, with sound and the tab visible. Confirm only when the presenter explains the plays over game footage and covers the result. **Use Gold in this tab** applies only to that exact game and time range until the page reloads, the publisher check expires or you choose **Undo**. A seek, a playback refusal or an early stop prevents approval. External links open on YouTube and can continue beyond the segment.

The player requests both timestamps and checks the video clock while playing. Player timing and seeks can introduce small differences at the boundaries. The site never grants global approval from browser input.

## Operator review

The read-only endpoint `/api/hosted-roundups?date=2026-12-31&period=day&league=NBA` includes source, program, IDs, boundaries in seconds, playback eligibility, and worker status. Use `period=game` with a date for all candidate chapters that day. Use `period=week` for weekly shows. Omit the date for recent daily or weekly shows.

1. Use the official embedded player in the target viewing environment. Check the start, advancing picture and audio, the stop after a seek, and progression to the next item. A working watch-page link alone is insufficient.
2. For a game, verify the teams, date and result. A presenter must explain the key plays over game footage and cover the outcome. Reject studio discussion alone, a live call alone, incomplete highlights and other games.
3. Record only a passed review. Run the command as the service account on the VM in the active release directory. Replace the example variables with the exact values from the API. Use the game date for chapters and the episode date for shows.

```sh
sudo -u sportsbigboard python3 tools/review_hosted.py confirm \
  --video="$video" --date "$game_date" --segment "$canonical_event_key:$start:$end" \
  --played-through --narrated-game
sudo -u sportsbigboard python3 tools/review_hosted.py confirm \
  --video="$video" --date "$episode_date" --played-through
sudo -u sportsbigboard python3 tools/review_hosted.py revoke \
  --video="$video" --segment "$canonical_event_key:$start:$end"
```

Revoke the episode decision by omitting the segment. An episode review does not approve any chapter. Revoking the whole show also suspends new device reviews. Revoking playback leaves the publisher link. To hide the entire episode, set `disabled` to true for the video ID in the private state file `/var/lib/sports-big-board/hosted-reviews.json`. Never commit that file or API credentials. The worker reads reviews every minute. Open boards keep results for up to two minutes. Playback needs a review from the past seven days and a current, unrestricted embed check from the past 24 hours. A changed timestamp or event ID requires a new review.

## Release checks

Run `bash VERIFY.sh` in a fresh release checkout to materialize the app and run the offline tests. Use `CHROMIUM_PATH=/path/to/chromium node tests/test_hosted_roundups_v6135.js` with Playwright and `CHROMIUM_PATH=/path/to/chromium node tests/test_chapter_review_v6136.js` for the separate browser tests. The simulated player verifies sequencing, fallback and boundaries. Count real Gold only after the official embed passes review.
