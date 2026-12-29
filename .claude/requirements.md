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

- User should see lyrics for the song show up on screen at the right point in the track (or slightly before the words are sung)
- User should see both the current line and next line of the song
- Lyrics should show up on the left and right of the screen, similar to how it is in karaoke screens
- In cases where karaoke-style lyrics do not sync, lyrics can be shown on the side of the screen.

#### Functional requirements

- Lyrics display should be synced up to when the singer actually starts singing
- If lyrics file doesn't exist in local database, it needs to be fetched and synced up to the track
- As one of the unique selling points of the app is that it allows different versions of songs (eg. live concert, covers, acoustic versions, etc.), it is expected that the lyrics do not sync well to the version of the song. In such cases, semi-static lyrics can be shown on the side of the screen.
  - Best case scenario is for the lyrics to scroll along with the music. We can use soundwave amplitudes of the vocal track to figure out the start and end of the track and scroll the lyrics accordingly.

#### Stage of Implementation

- [ ] POC
- [ ] Functional Testing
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
