## Features

### Pitch change

#### User story

- User needs to be able to change the pitch of the song
- User able to see current pitch relative to song's base pitch

#### Functional requirements

- Pitch change should be seamless (video continues playing, audio continues from where pitch change occurred)
- Pitch change should take no more than 5 seconds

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

#### Stage of Implementation

- [ ] POC
- [ ] Functional Testing
- [ ] Optimisation
- [X] Implemented

### Lyrics display

#### User story

- User should see lyrics for the song show up on screen at the right point in the track (or slightly before the words are sung), also when the video has lyrics of its own
- User should see both the current line and next line of the song
- Lyrics should show up on the left and right of the screen, similar to how it is in karaoke screens
- User should be able to decide that the lyrics don't match the song, and switch to a lyrics display on the right side of the screen, with one quick press during the song
- User should not have to tune the timing of the lyrics
- User should be able to turn the lyrics off

#### Functional requirements

Fetching

- If the lyrics don't exist in the local database, they should be fetched from a website and saved with the song. LRCLIB only for now
- Artist and title should be worked out from the YouTube title, English or Chinese, however it is dressed up. The app's existing title clean-up should be reused where possible
- Lyrics of the wrong song are worse than none. The song's length should be used to pick the right version, and the other close results kept
- Fetching should be done by the time the song is up for playback, and should never hold up a song
- Later: other websites for the songs that LRCLIB doesn't have

Synced display

- Lyrics display should be synced up to when the singer actually starts singing
- As one of the unique selling points of the app is that it allows different versions of songs (eg. live concert, covers, acoustic versions, etc.), it is expected that the lyrics do not sync well to the version of the song. That is what the side display is for
- No syllable matching, and no control to shift the timing

Side display

- Lyrics should auto-scroll along with the song, with the vocal track as the cue: they start at its first sound and end at its last
- Until the end of the vocals is known, the end of the song is used as an estimate. When it is known only the scrolling speed should change, gradually. The lyrics should never jump to another point
- Should be light enough for old laptops, which are separating vocals at the same time

#### Stage of Implementation

- [ ] POC
- [X] Functional Testing
- [ ] Optimisation
- [ ] Implemented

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

- [ ] POC
- [ ] Functional Testing
- [ ] Optimisation
- [ ] Implemented

### Windows standalone build

#### User story

- User should be able to run the app on any old Windows laptop without installing Python or Docker
- User should be able to download and play songs straight away, without updating yt-dlp first

#### Functional requirements

- App should come as a folder that can be unzipped and started by double-clicking `pikaraoke.exe`, with everything it needs inside
- Build should run on GitHub Actions and include the latest yt-dlp each time
- Pitch change and vocal track toggle should work the same as when running from Python

#### Stage of Implementation

- [ ] POC
- [ ] Functional Testing
- [ ] Optimisation
- [X] Implemented

### Saved logs

#### User story

- User should be able to see what the app logged after it froze or crashed, without copying text from the console window
- User should be able to send the logs to someone who can look into the problem

#### Functional requirements

- Each start of the app should save what it logs to a new file in a logs folder, up to the moment the app stops, even if it crashes
- Old logs should be deleted automatically so that they don't fill up an old laptop: the newest 10 files are kept, of up to 5MB each
- Host should be able to download the logs from the Info page
- Logs should not contain passwords

#### Stage of Implementation

- [ ] POC
- [ ] Functional Testing
- [ ] Optimisation
- [X] Implemented
