// Plays a song in real Chrome and looks at the lyrics.
import { chromium } from "playwright-core";
import { execSync } from "node:child_process";
import fs from "node:fs";
const [base, songs, out] = process.argv.slice(2);
fs.mkdirSync(out, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const post = (path, body) => fetch(base + path, { method: "POST", body, headers: body ? { "Content-Type": "application/x-www-form-urlencoded" } : {} , redirect: "manual"});
const np = async () => (await fetch(base + "/now_playing")).json();
const enqueue = (name) => post("/enqueue", new URLSearchParams({ song_to_add: `${songs}\\${name}`, song_added_by: "Test" }).toString());
const browser = await chromium.launch({ channel: "chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
const page = await browser.newPage({ viewport: { width: 1368, height: 912 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
await page.goto(base + "/splash");
const remote = await browser.newPage({ viewport: { width: 420, height: 900 } });
remote.on("pageerror", (e) => errors.push("remote " + e));
await remote.goto(base + "/");
const t = () => page.evaluate(() => document.getElementById("video").currentTime);
const until = async (s) => { for (let i = 0; i < 600 && (await t()) < s; i++) await sleep(100); };
const cpu = () => Number(execSync(`powershell -NoProfile -Command "(Get-Process chrome | Measure-Object CPU -Sum).Sum"`).toString().trim());
const cdp = await page.context().newCDPSession(page); await cdp.send("Performance.enable");
const main = async () => Object.fromEntries((await cdp.send("Performance.getMetrics")).metrics.map((m) => [m.name, m.value]));
const load = async (label, ms = 5000) => {
  const [c0, m0] = [cpu(), await main()]; await sleep(ms); const [c1, m1] = [cpu(), await main()];
  const wall = m1.Timestamp - m0.Timestamp;
  console.log(`${label}: all of Chrome ${((c1 - c0) / wall * 100).toFixed(0)}% of a core; page ${((m1.TaskDuration - m0.TaskDuration) / wall * 100).toFixed(1)}% busy, script ${((m1.ScriptDuration - m0.ScriptDuration) / wall * 100).toFixed(1)}%, layouts ${m1.LayoutCount - m0.LayoutCount}`);
};
await enqueue("Nobody - Made Up Song---abcdefghijk.mp4");
for (let i = 0; i < 90; i++) { if ((await np()).now_playing_url) break; await sleep(1000); }
await until(4);
console.log("state", JSON.stringify((await np()).lyrics));
await until(13); await page.screenshot({ path: `${out}/karaoke-13s.png` });
await remote.screenshot({ path: `${out}/remote.png`, fullPage: true });
await until(20.3); await page.screenshot({ path: `${out}/karaoke-20s.png` });
await remote.click('#lyrics-modes [data-mode="side"]'); await sleep(400);
console.log("mode after pressing Side:", await page.evaluate(() => document.getElementById("lyrics").dataset.mode), "- pressed at", (await t()).toFixed(1));
await page.screenshot({ path: `${out}/side-early.png` });
// Watch the scroll until the end of the singing is found and beyond
const steps = await page.evaluate(() => new Promise((done) => {
  const seen = []; const v = document.getElementById("video"); const text = document.getElementById("lyrics-side-text");
  const timer = setInterval(() => {
    seen.push([+v.currentTime.toFixed(2), +lyricsDisplay.scroll.progress.toFixed(4), -Number(text.style.transform.split(",")[1].replace("px", "")), lyricsDisplay.info.vocals_end]);
    if (v.currentTime > 45) { clearInterval(timer); done(seen); }
  }, 200);
}));
let worst = 0; for (let i = 1; i < steps.length; i++) worst = Math.max(worst, Math.abs(steps[i][2] - steps[i - 1][2]) / Math.max(steps[i][0] - steps[i - 1][0], 0.05));
const known = steps.find((s) => s[3] !== null);
console.log(`scroll: ${steps.length} looks, fastest ${worst.toFixed(1)} px/s, end of singing known at ${known?.[0]}s as ${known?.[3]}s`);
steps.filter((_, i) => i % 12 === 0).forEach((s) => console.log("   ", ...s));
await page.screenshot({ path: `${out}/side-45s.png` });
const press = async (mode) => { await remote.click(`#lyrics-modes [data-mode="${mode}"]`); await sleep(500); };
for (const mode of ["off", "karaoke", "side", "off", "karaoke", "side"]) { await press(mode); await load(mode, 3200); }
await press("off"); await page.screenshot({ path: `${out}/off.png` });
await press("side");
await until(74); console.log("at the end of the singing", await t(), await page.evaluate(() => lyricsDisplay.scroll.progress)); await page.screenshot({ path: `${out}/side-74s.png` });
await remote.click('#lyrics-modes [data-mode="karaoke"]');
await post("/skip"); await sleep(1500);
console.log("after skip: mode", await page.evaluate(() => document.getElementById("lyrics").dataset.mode), "frame", await page.evaluate(() => lyricsDisplay.frame));
// The same lyrics as an .ass file, through the subtitle engine the app already has
await enqueue("Subtitles---ccccccccccc.mp4");
for (let i = 0; i < 60; i++) { if ((await np()).now_playing?.includes("Subtitles")) break; await sleep(1000); }
await until(1); await until(16); await page.screenshot({ path: `${out}/ass.png` }); await press("off"); await until(32); for (let i = 0; i < 2; i++) await load("same lyrics as .ass", 3200);
await page.setViewportSize({ width: 1920, height: 1080 }); await sleep(500);
console.log("errors:", errors.length ? errors.slice(0, 10) : "none");
await browser.close();
