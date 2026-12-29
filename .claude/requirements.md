## Features

### Pitch change

#### User story

- User needs to be able to change the pitch of the song
- User able to see current pitch relative to song's base pitch

#### Functional requirements

- Pitch change should be seamless (video continues playing, audio continues from where pitch change occurred)
- Pitch change should take no more than 5 seconds

#### Progress

##### live-pitch-shifting

Live, non-restart pitch changing via ffmpeg's azmq control socket driving an always-on rubberband filter, so a pitch change is a runtime command to the existing ffmpeg process rather than a new one. Required pacing ffmpeg to real time (`-re`) and forcing a 3s keyframe interval, since without them the encoder races ahead of playback and the control socket goes silently unresponsive. Fully working end-to-end (verified with real zmq round-trips against a running stream), but doesn't meet the 5-second requirement: song start and the delay before a pitch change is actually audible both land around 9-25s depending on source, an inherent cost of the HLS buffering needed for reliability. Set aside in favor of pitch-resume-position for speed, but structurally the more robust of the two since it has none of the restart-coordination bugs found on that branch.

##### pitch-resume-position

Restart-based: transpose requeues the current song with the new pitch and resumes ffmpeg from the last playback position, meeting the 5-second requirement (~3s in practice). Debugging surfaced four distinct bugs from the restart itself corrupting client state (a skip-triggered video hide blocking a since-added freeze-frame overlay, two separate stale-position races that made the new stream seek past segments it hadn't generated yet, and an unguarded subtitle-worker teardown that could silently abort the whole swap) - all fixed. Two issues remain open: audio/video sync after a transpose is inconsistent between runs at the same semitone shift (not a fixed offset, so not fixable via the avsync setting), and a mid-song crash observed on at least one song with no confirmed root cause yet. Both are suspected to share the same underlying cause as the fixed bugs - ffmpeg isn't paced to real time on this branch - but that fix was deliberately not applied since it would erode the restart-speed advantage that motivated this approach.

##### pitch-render-pi-perf

Pre-rendered audio-track switching (the approach merged from audio-track-switch-poc) made usable on a Raspberry Pi 4. Every key in +/-6 is rendered as its own audio-only HLS rendition, shifted by resampling plus atempo and encoded as 16-bit FLAC, about 30x faster than playback on a Pi 4 against 6x for the rubberband + AAC it replaces. Renders are paced: one runs at a time, each kept just ahead of the playhead and frozen otherwise, every key made switchable before any builds extra lead. On device, song start takes about 2s, nearby keys switch near-instantly and the furthest within a few seconds, meeting the 5-second requirement. FLAC costs about 430MB per five-minute song across all keys, so on a 2GB Pi whose /tmp is RAM-backed the app should be started with TMPDIR on disk. Measurements along the way ruled out storage speed (SSD vs microSD made no difference) and rubberband tuning as levers.

#### Stage of Implementation

- [ ] POC
- [ ] Functional Testing
- [ ] Optimisation
- [X] Implemented

### Vocal track toggle

#### User story

- User should be able to toggle on and off the vocal track

#### Functional requirements

- Vocal track should be separate from the backing track
- Track artifact (both vocal and backing) should be kept to a minimum (at dev's discretion)
- On toggle, both vocal and backing tracks should continue seamlessly
- Track switch should take no more than 5 seconds

#### Progress

###### demucs-vocal-separation

Vendors the Demucs fork as a submodule (`vendor/demucs`, a real uv dependency, so plain `uv run pikaraoke` works) and separates each song once, caching a vocals-removed mp3 under `<songs>/.stems/` keyed by YouTube ID, with a size/mtime fingerprint for staleness and cleanup on song delete; the isolated vocal stem is discarded since the original file already serves as the vocals-on side of the toggle. A `vocal_separation` preference (off by default, `background`, `before_play`) and a `vocal_separation_device` preference (`auto`/`cpu`/`cuda`) control it. Downloads and songs already in the library are both covered: queueing a song starts a background separation, and in `before_play` mode playback waits for it behind a "Separating vocals" message on the splash screen. Verified end to end on the RTX 4080 (5s for a 20s clip on GPU, 12s on CPU) and through the running app. The mp3 is encoded by ffmpeg from demucs' lossless output rather than by demucs' own encoder, which left it 25ms late; measured at zero samples of offset against the original. The toggle is live: pre-rendered audio renditions are keyed by `(semitones, vocals_on)`, so a vocals switch or a key change is an HLS audio-track switch with no restart, and a "Vocals: On/Off" button on the remote uses it (`/vocals/on|off`). Vocals-off tracks are declared in the master playlist whenever separation is enabled but only switchable once the song's track exists; in background mode the button starts disabled and enables itself over the socket when separation finishes. Verified against the running app: the vocals-off rendition matches the karaoke stem (0.9997 correlation), and is sample-aligned with the vocals-on one (0 samples), with a switch taking under a second. Not yet done: songs always start with vocals on, and the two preferences are set in config.ini rather than the settings page.

##### mdx-vocal-separation

Branched from demucs-vocal-separation, which stays as the working Demucs version (GPU separation of the whole song before it plays). Demucs proved too slow without an NVIDIA GPU: ~31 minutes per song and ~2GB on the Pi, ~6-8 minutes on a simulated Surface Pro 6. This branch swaps it for the UVR MDX-Net model UVR_MDXNET_9482, run with numpy and onnxruntime in its own process (pikaraoke/lib/mdx.py), with the model downloaded and checksummed on first use. PyTorch, the demucs submodule and its CI workarounds are gone; onnxruntime sits in the optional vocal-separation group because it has no Alpine (Docker) packages, and only installs on Python 3.11+, 64-bit and Apple Silicon. Everything else (cache, modes, toggle) is unchanged: on the dev PC a full song separates in ~51s on the CPU, stays sample-aligned with the original, and toggles live. Measured speed: ~0.2s per second of audio on the dev PC, 0.28-0.51s on the simulated Surface, 2.5s on the Pi. Quality is below Demucs and varies by song (12.6dB agreement with Demucs on Bedshaped, 20dB on Step Aside). Separation now runs ahead of the playhead instead of before the song: the separator writes raw PCM as it goes, a vocals-off rendition follows that growing file through a pipe until separation finishes, and the song about to play jumps the separation queue (interrupting another song, which restarts later). before_play now waits only for a 15s head start, so a new song starts ~4.5s after queueing on the dev PC instead of ~52s, and background mode starts immediately with vocals switchable ~3s in. A toggle pressed while the vocals-off track is still behind the playhead is refused rather than stalling the player. Verified end to end: the streamed vocals-off track matched the final cached one across the whole song (one constant codec offset, no gaps or repeats) and stayed sample-aligned with the vocals-on track. On the Surface Pro 6, vocals off was the slowest control and could freeze the song, because separation there can run near or below playback speed, so a track that was ahead when switched to got caught up by the playhead. Vocals off now waits until the track is 15s ahead and separation, measured over the last 30s, will finish before the playhead catches it, then switches by itself (or says this computer is too slow for this song); while a song is separating, only the key being sung follows its growing track, about 10% less load on separation. Separation now starts at the beginning of the pause before a song, and in background mode the pause lasts (up to 20s) until vocals off is ready, so a song not yet separated starts with vocals off available (~5s on a 4-core test machine). It uses every physical core, the cached track is FLAC (lossless, 3x quicker to encode than the old mp3, which is still read), and on Windows the DirectML build of onnxruntime can run it on the graphics chip. A benchmark (first separation, or Run benchmark on the info page with test song \_PpoLowlXzE, or `python -m pikaraoke.lib.mdx --benchmark`) picks the fastest of CPU half/all cores and GPU (only if its output matches) and keeps it in separation_profile.json, with a speed updated after each song so vocals off is judged from the first second. Measured on a 4-vCPU cloud machine: 5x playback on 4 threads, 3.5x on 2; GPU untested.

##### vocal-reduction-filter

Implements vocal reduction via ffmpeg's stereotools center-channel-cancellation filter (mode 10), wired through the same restart-and-resume mechanism as transpose, with a shared `_restart_current_with` helper so toggling one setting preserves the other. Explicitly labelled experimental in the UI: this is phase cancellation, not source separation, so it also attenuates other centered instruments and does nothing for off-center vocals - quality varies by song. Already has a `videoLoadGeneration` guard in splash.js against stale timers/events from a superseded video load, a race class also found (and fixed differently) on pitch-resume-position, but has not received that branch's other restart-related fixes (freeze-frame, stale-position races, subtitle-dispose guard), so likely shares some of the same failure modes. Not tested hands-on this session.

#### Stage of Implementation

- [ ] POC
- [ ] Functional Testing
- [ ] Optimisation
- [X] Implemented

### Lyrics display

#### User story

- User should see lyrics for the song show up on screen at the right point in the track (or slightly before the words are sung)
- User should see both the current line and next line of the song
- Lyrics should show up on the left and right of the screen, similar to how it is in karaoke screens
- In cases where karaoke-style lyrics do not sync, lyrics can be shown on the side of the screen.

#### Functional requirements

- Lyrics display should be synced up to when the singer actually starts singing
- If lyrics file doesn't exist in local database, it needs to be fetched and synced up to the track
- As one of the unique selling points of the app is that it allows different versions of songs (eg. live concert, covers, acoustic versions, etc.), it is expected that the lyrics do not sync well to the version of the song. In such cases, semi-static lyrics can be shown on the side of the screen.
  - Best case scenario is for the lyrics to scroll along with the music. We can use soundwave amplitudes of the vocal track to figure out the start and end of the track and scroll the lyrics accordingly.


#### Progress

### Vocal and Instrumental Track Volume Control

Note: through testing, the non-vocal track obtained after vocal separation can be quite soft (I don't think it's the fault of the vocal separation module).

#### User story

- User wants to have vocal track at softer volume as a guide to know the key to sing in
- User wants to increase volume of instrumental track to have more confidence in their voice
- User wants to decrease volume of instrumental track to have their voice be louder

#### Functional requirements

- Volumes of both vocal and non-vocal tracks should be controllable
- Both tracks should be well synchronised

#### Stage of Implementation

- [X] POC
- [ ] Functional Testing
- [ ] Optimisation
- [ ] Implemented
