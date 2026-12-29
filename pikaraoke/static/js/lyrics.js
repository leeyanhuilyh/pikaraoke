// Shows the current song's lyrics over the video on the splash screen, in one of
// two ways: "karaoke", two lines that fill in as they are sung, or "side", all of
// them scrolling down the right. The host picks one on the remote.
//
// Lyrics come from a website, so they only ever go into the page as text.

// How fast the side display runs is worked out again whenever more is known about
// where the singing ends, and it only ever changes speed: a jump would make the
// singer lose their place.
class LyricsScroll {
  static EASE_SECONDS = 4; // how gradually it takes on a new speed
  static SEEK_SECONDS = 2; // a longer step than this is the video being moved
  static MAX_SPEEDUP = 2.5; // times the speed for the whole song, when it is behind

  constructor() {
    this.reset();
  }

  reset() {
    this.progress = 0; // how far down the lyrics, 0 to 1
    this.speed = 0; // progress per second
    this.last = null;
  }

  // Progress at `now`, for singing from `start` to `end`, all in seconds of the
  // song. `start` is null while it isn't known, and `end` may be an estimate.
  advance(now, start, end) {
    const elapsed = this.last === null ? -1 : now - this.last;
    this.last = now;
    const average = start === null ? 0 : 1 / Math.max(end - start, 1);
    if (elapsed < 0 || elapsed > LyricsScroll.SEEK_SECONDS) {
      const singing = start !== null && now > start;
      this.progress = singing ? Math.min(1, (now - start) * average) : 0;
      this.speed = singing && this.progress < 1 ? average : 0;
      return this.progress;
    }
    let wanted = 0;
    if (start !== null && now >= start) {
      // Whatever came before, what is left has to fit in the time that is left.
      const needed = (1 - this.progress) / Math.max(end - now, 0.1);
      wanted = Math.min(needed, average * LyricsScroll.MAX_SPEEDUP);
    }
    this.speed += (wanted - this.speed) * Math.min(1, elapsed / LyricsScroll.EASE_SECONDS);
    this.progress = Math.min(1, this.progress + this.speed * elapsed);
    return this.progress;
  }
}

class LyricsDisplay {
  // Often enough to look smooth, and half the work of drawing at the screen's rate.
  static FRAME_MS = 30;

  constructor(root, video) {
    this.root = root;
    this.video = video;
    this.slots = [...root.querySelectorAll(".lyrics-line")].map((element) => ({
      element,
      words: element.querySelector(".lyrics-words"),
      fill: element.querySelector(".lyrics-fill"),
      line: null,
    }));
    this.panel = root.querySelector("#lyrics-side");
    this.text = root.querySelector("#lyrics-side-text");
    this.scroll = new LyricsScroll();
    this.info = null;
    this.song = null;
    this.lines = [];
    this.lastFrame = 0;
    this.frame = null;
    window.addEventListener("resize", () => this.layOut());
  }

  // Take in a now_playing update.
  async update(np) {
    this.info = np.now_playing_url ? np.lyrics : null;
    this.duration = np.now_playing_duration;
    if (!this.info) {
      this.clear();
      return;
    }
    const song = `${np.now_playing_url} ${this.info.id}`;
    if (song !== this.song) {
      this.clear();
      this.song = song;
      const response = await fetch(withBasePath("/now_playing/lyrics"));
      if (!response.ok || this.song !== song) return;
      const lyrics = await response.json();
      if (this.song !== song) return; // it changed while they were on their way
      // Two slots taken in turns, so the next line is up while this one is sung.
      this.lines = lyrics.lines.map((line, i) => ({ ...line, slot: i % 2 }));
      this.text.replaceChildren(
        ...lyrics.plain.map((words) => {
          const p = document.createElement("p");
          p.textContent = words || "\u00a0";
          return p;
        })
      );
    }
    if (this.root.dataset.mode !== this.info.mode) {
      this.root.dataset.mode = this.info.mode;
      this.layOut();
    } else if (!this.height) {
      this.layOut();
    }
    this.draw();
    if (this.frame === null) this.frame = requestAnimationFrame((now) => this.tick(now));
  }

  clear() {
    this.song = null;
    this.lines = [];
    this.root.dataset.mode = "off";
    this.text.replaceChildren();
    this.scroll.reset();
    this.slots.forEach((slot) => this.show(slot, null));
    if (this.frame !== null) cancelAnimationFrame(this.frame);
    this.frame = null;
  }

  // Sizes are only read here, since reading them on every frame makes the browser
  // work out the layout again each time.
  layOut() {
    this.height = this.text.offsetHeight;
    this.visible = this.panel.clientHeight;
    this.slots.forEach((slot) => slot.line && this.fit(slot));
  }

  tick(now) {
    this.frame = requestAnimationFrame((next) => this.tick(next));
    if (now - this.lastFrame < LyricsDisplay.FRAME_MS || this.video.paused) return;
    this.lastFrame = now;
    this.draw();
  }

  draw() {
    const now = this.video.currentTime;
    // Kept going while hidden, so that switching to it lands in the right place.
    const progress = this.scroll.advance(now, this.singingStart(), this.singingEnd());
    if (this.info.mode === "side") this.drawSide(progress);
    if (this.info.mode === "karaoke") this.slots.forEach((slot, i) => this.drawLine(slot, i, now));
  }

  singingStart() {
    if (this.info.vocals_start !== null) return this.info.vocals_start;
    // The separation that finds it is still ahead of the song, so it is silence so far.
    if (this.info.finding_vocals) return null;
    return this.lines.length ? this.lines[0].start : 0;
  }

  singingEnd() {
    return this.info.vocals_end ?? this.duration ?? this.video.duration;
  }

  // The line that should be sung now is in the middle, except near either end,
  // where the text stays put so that the panel is always full.
  drawSide(progress) {
    const furthest = Math.max(0, this.height - this.visible);
    const offset = Math.min(furthest, Math.max(0, progress * this.height - this.visible / 2));
    this.text.style.transform = `translate3d(0, ${-offset.toFixed(2)}px, 0)`;
  }

  drawLine(slot, i, now) {
    const line = this.lines.find((l) => l.slot === i && l.show <= now && now < l.hide) || null;
    if (line !== slot.line) this.show(slot, line);
    if (!line) return;
    const sung = Math.min(1, Math.max(0, (now - line.start) / (line.end - line.start)));
    if (sung !== slot.sung) {
      slot.sung = sung;
      slot.fill.style.clipPath = `inset(-20% ${((1 - sung) * 100).toFixed(2)}% -20% 0)`;
    }
  }

  show(slot, line) {
    slot.line = line;
    slot.sung = null;
    slot.words.textContent = line ? line.text : "";
    slot.fill.textContent = line ? line.text : "";
    if (line) this.fit(slot);
  }

  // Long lines get smaller rather than wrapping, as the fill runs along one line.
  fit(slot) {
    slot.element.style.fontSize = "";
    const room = this.root.clientWidth * 0.9;
    const width = slot.words.offsetWidth;
    if (width > room) slot.element.style.fontSize = `${(room / width) * 100}%`;
  }
}

if (typeof module !== "undefined") module.exports = { LyricsScroll };
