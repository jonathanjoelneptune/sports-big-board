# Hosted shows and Gold chapters

Open **Roundups** next to the score filters. **Daily** follows the game date. **Weekly** includes programs published in the seven days ending on the selected date and episodes with a matching chapter on that game date. **Recent shows** lists the latest available programs in that category. A YouTube link starts at the publisher's timestamp. YouTube controls where external playback ends.

| Program | Source | What the board can use |
|---|---|---|
| NBA Nightly Recap | [NBA](https://www.youtube.com/@NBA) | Full episode and matched final games. Three starter episodes are link-only after embed refusals. |
| NFL PrimeTime | [NFL on ESPN](https://www.youtube.com/@ESPNNFL) | Weekly episode and bounded matchups in the same NFL season and week. |
| SportsCenter with Scott Van Pelt | [ESPN](https://www.youtube.com/@espn) and [NFL on ESPN](https://www.youtube.com/@ESPNNFL) | Official uploads with publisher chapters and a known game day, NFL week or corroborated overnight NFL slate. |
| Existing Silver recaps | Pinned league and network channels | The full program remains Silver. Each timed matchup needs its own review. |
| Boomer’s 3 Fastest Minutes | [NFL on ESPN](https://www.youtube.com/@ESPNNFL) | Standalone episodes. A rapid montage alone cannot establish a complete individual game recap. |
| NFL GameDay Final | NFL Network | Publisher chapters within one regular-season week. No inferred end for the last game. |
| MLS Matchday | CBS Sports Golazo America | A scored matchup must agree with the clubs, their final score and a unique result in the five days ending on publication. |
| NFL Postgame Recap | CBS Sports HQ | A named regular-season week and explicit matchup boundaries. |
| [FastCast](https://www.mlb.com/video/topic/fastcast) | MLB.com | The whole show stays Silver. Eligible timed segments can earn automatic Gold. |
| Standalone games | Sportsnet, NHL, MLB, MLS, NBC Sports, NBA on NBC, SportsNet Pittsburgh, Chargers and Padres | **Include highlights** in Commentary shows additional packages with unconfirmed narration. The original tier remains available. |

The worker resolves 15 YouTube channels in one request. Each hourly poll checks up to three recent pages, rotating the three original channels every one or two polls and adding the other publishers in turn. Deeper scans resume across restarts, up to 20 pages of 50 uploads per channel per pass. Each poll checks at most one older page. Archive work uses up to 12 of the same 96 daily provider calls and reserves room for fresh shows. The cache holds at most 40 current and 32 historical records plus 31 fixed discovery IDs that require the same availability checks. Seven days without revalidation removes a record from view. Check channelsResolved, archivePagesToday and archiveFailures in the hosted endpoint to see scan progress. An archived upload still needs a matching game on the board.

A standalone game needs a supported publisher title with both teams and an explicit game date. It can use the complete video only for an unambiguous final, with no unrelated timestamps. It never becomes a Silver show. The automatic ranking prioritizes confirmed Gold, then timed commentary, hosted highlights and other hosted segments. A program name or highlight description is a clue. It cannot certify playback, speech or footage.

For authorized feeds, each private chapter review can include a `timedEvidence` object containing the exact `channelId`, `durationSeconds`, `captions` as [start, end, text] and `footage` as [start, end, canonicalEventKey]. All times are absolute video seconds within that chapter. Two distinct play calls must overlap matching game footage, with a separate check for language describing the result. Only derived hints reach viewers. YouTube metadata does not supply this evidence. The board uses official MLB caption tracks in memory and publishes only derived timing and review hints. It does not transcribe YouTube videos. YouTube clips retain the human review path.

The board stores metadata and review decisions. Video stays with the publisher. A game must be final and unambiguous. For publisher chapters, the next timestamp defines the end, even for a press conference or other non-game segment. Missing stops, repeated matchups, schedule ambiguity, and contradictory completion signals disqualify a chapter. A full show never fills an individual game's recap slot. An embed failure falls back to other eligible media.

The worker also reads up to 12 eligible Silver programs from the previous 35 calendar days. It verifies the video ID, channel, title, availability and chapter list with the publisher. It does not change the original Silver records or duplicate video files. Videos with no trustworthy timestamps stay whole. An undated NFL on ESPN show needs at least two distinct bounded matchups that match the same final slate within one day of publication. The two reviewed Week 16 airings have pinned game dates. The Giants and Lions highlights stop at the start of the analyst segment. Unlisted episodes are excluded.

## FastCast

The worker checks the latest two game editions and a pool of 53 publisher dates. On an empty cache, it checks four archive pages and then up to two more per available minute. A dated view can prioritize a due game. The worker reserves the other slot for the oldest due date. It rechecks successful archive dates after 18 hours and retries failures after four hours. Publisher eligibility expires at 24 hours. Loading the board only reads a snapshot.

A 4 KiB seek establishes that the publisher supports ranges for the Silver show. Each preview needs a unique, completed matchup, both clubs, and at least two play descriptions. The worker excludes repeated matchups, conflicting dates and doubleheaders. It uses nearby captions to complete sentences where possible. Boundaries are estimates. It keeps derived times and match evidence on disk, without caption text or copies of the show.

## Automatic Gold

In **Roundups → Commentary**, select **Gold only**. **Gold · Auto-checked** means that this exact program, game and time window passed all three checks. The first supported source is MLB FastCast.

1. The official caption track must include two separate calls, a game ending, the winning team and a score that agrees with the final. The worker screens this before opening a video.
2. A disposable Chrome session plays the time window. The audio check looks for varying speech-band energy. The picture check looks for motion, turf and infield views. At least two separate calls must align with both signals. The browser sends the worker counts, never frames, audio or caption text.
3. The player must reach the end with samples throughout the segment. A failed seek, frozen image, silence or incomplete scan keeps the clip out of automatic Gold.

These signals can misclassify crowd noise or a broadcast graphic. They do not identify commentators. The same rules do not apply to other sports or to closed embeds. A private revocation takes precedence. Revised timestamps, captions, stream identity or scores require another check. Approval expires at the earlier of seven days or the current publisher check. The same approved chapter appears on the matching historical final and in Commentary. The player enforces both bounds and keeps a same-game fallback.

The existing audit browser uses a temporary profile on the media disk. Only one commentary check runs at a time, with a rolling limit of 24 attempts per day. The worker checks short eligible segments first. It measures coverage against the video clock so slower decoding on a shared CPU cannot inflate the evidence. Playback and system pressure interrupt background checks. The hosted endpoint exposes archive progress under `status.fastcast`, scan state and the last failure stage under `status.commentary`, and evidence summaries under `chapter.quality`. Automatic Gold counts reflect the requested view. Other streams still require manual confirmation through the official player.

## Review a chapter on this device

Choose **Preview** in Commentary or **Review** next to a matchup. The player reconnects once on a transient startup failure. Embed refusals and pauses stay under viewer control. Watch the full segment in the official player, with sound and the tab visible. Confirm only when the presenter explains the plays over game footage and covers the result. **Use Gold in this tab** applies only to that exact game and time range until the page reloads, the publisher check expires or you choose **Undo**. A seek, a playback refusal or an early stop prevents approval. External YouTube links can continue past the segment. MLB.com links open the full show.

The player requests both timestamps and checks the video clock while playing. Player timing and seeks can introduce small differences at the boundaries. The site never grants global approval from browser input.

## Operator review

For FastCast use the exact `mediaId` from the show in place of a YouTube ID. The review tool also binds the decision to the stream URL and duration. A replacement stream requires a fresh review.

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
