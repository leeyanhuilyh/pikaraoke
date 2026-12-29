# Progress

One paragraph per feature in [requirements.md](requirements.md), updated when a PR merges. The longer notes on each branch are in the history of requirements.md (last at 4e4f583).

## Pitch change

Implemented (PR 1, Sep 2026; PR 4, Oct 2026). The video is rendered once and every key from -6 to +6 is its own audio-only HLS track, so a key change is an audio-track switch: the video never stops, nearby keys switch near-instantly and the furthest take a few seconds. PR 4 made this usable on a Raspberry Pi 4 by shifting pitch with resampling plus atempo and encoding FLAC (about 30x playback speed, against 6x for rubberband + AAC), and by rendering one key at a time, just ahead of the playhead. All 13 keys take about 430MB of temporary space for a five-minute song, so a Pi whose /tmp is in RAM should be started with TMPDIR on disk. Set aside: `live-pitch-shifting` (ffmpeg controlled live over zmq; robust, but 9-25s before a change is heard) and `pitch-resume-position` (restart and resume; about 3s, but with inconsistent audio sync and an unexplained crash). Never ticked off in PR 4's test plan: the old restart path, used when `pitch_window_semitones` is 0.

## Vocal track toggle

Implemented (PR 5, Dec 20 2026; PR 7, Dec 29 2026). Vocals are removed by the MDX-Net model UVR_MDXNET_9482 on onnxruntime, running just ahead of the playhead, and the result is cached as FLAC next to the songs; Vocals On/Off is then an audio-track switch like a key change. PR 7 made it work on slow laptops: separation starts in the pause before a song, the pause lasts (up to 20s) until vocals off can stay ahead, and a benchmark picks the fastest of CPU or graphics chip and remembers it. On the Surface Pro 6 it runs on the graphics chip at 3.83x playback speed, with a song that isn't separated yet ready after about 7s. The Raspberry Pi 4 managed only about 0.4x when measured in October, before PR 7's speed-ups, so there a song has to be separated before it is played. Set aside: `demucs-vocal-separation` (PR 3, closed; better quality, but 6-8 minutes a song on a simulated Surface and about 31 on the Pi) and `vocal-reduction-filter` (ffmpeg centre-channel cancellation; also weakens other centred instruments). Still open: songs always start with vocals on; `vocal_separation` can only be changed in config.ini (`background` by default in the Windows build, `off` elsewhere); it is unavailable in Docker, on Python 3.10, on Intel Macs and on 32-bit ARM; and on an earlier PR 7 build the vocals button was disabled at the start of a song and quoted a 32s wait after going to +1 and back to 0, which hasn't been rechecked on the merged version.

## Lyrics display

Early trial only, nothing committed: no branch or PR has any work on it. On Sep 14 2026 a hand-timed `.ass` file placed next to the song showed two alternating karaoke lines (upper left and lower right, filling as they are sung) with the app's existing `.ass` subtitle support. A small script, `lrc2ass.py`, then turned LRCLIB's synced lyrics into such a file, with an offset for versions that start earlier or later; it was only shared in that Claude Code session. LRCLIB gives only the start time of each line, so the fill within a line is evenly spread rather than matched to the singing. Not done yet: fetching lyrics in the app, matching them to the version of the song being played, and the scrolling fallback at the side of the screen.

## Vocal and instrumental track volume control

No branch or PR has any work on it yet. The app has a single volume for the whole song, and the vocals-on track is the original recording, so there is no separate vocal track to set a volume on.

## Windows standalone build

Implemented (PR 6, Dec 27 2026). A GitHub Actions workflow builds a zip (165MB) that runs on Windows with nothing installed: it carries its own Python, ffmpeg, deno and the newest yt-dlp, and has vocal separation on by default. Each build is started and played for 90 seconds with ten key and vocals switches before it is uploaded. Fixed along the way: search failing with WinError 50, songs freezing on locked playlists, the server stalling after many switches, the model download failing on missing certificates, and the app freezing when console text was selected. Tested by hand on the Surface Pro 6.

## Saved logs

Implemented (PR 9, Dec 2026). Everything the console shows is also written to a new file at each start, in `%APPDATA%\pikaraoke\logs` on Windows and `~/.pikaraoke/logs` elsewhere, line by line so that it survives a crash. The newest 10 files are kept and a file that reaches 5MB continues in a new one, so the logs take 50MB at most; both limits are constants at the top of `pikaraoke/lib/run_log.py`. "Download logs" on the Info page gives the host all of them in one zip, since after a crash the useful one is the previous run's. Errors from yt-dlp searches and from ffmpeg failing to prepare a song, which used to reach only the console or nothing at all, are in the log too, and passwords are left out. Not covered: a crash before the app has loaded, and the last seconds before the whole computer loses power.
