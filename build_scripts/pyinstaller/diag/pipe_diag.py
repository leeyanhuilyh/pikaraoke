# TEMPORARY diagnostic: does ffmpeg get raw PCM through a pipe on Windows? Removed before review.
import os
import sys

if sys.argv[1] == "gevent":
    from gevent import monkey

    monkey.patch_all()
import subprocess  # noqa: E402

pcm = os.urandom(44100 * 4 * 20)  # 20 s of noise, every byte value
out = os.path.join(os.environ["TEMP"], f"pipe-diag-{sys.argv[1]}.wav")
cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", "44100", "-ac", "2", "-i", "pipe:", out]
proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
written = 0
try:
    for i in range(0, len(pcm), 1 << 16):
        proc.stdin.write(pcm[i : i + (1 << 16)])
        written += len(pcm[i : i + (1 << 16)])
    proc.stdin.close()
except OSError as e:
    print(f"write failed after {written} bytes: {e!r}")
code = proc.wait()
err = proc.stderr.read().decode(errors="replace")[:500]
size = os.path.getsize(out) if os.path.exists(out) else 0
print(f"{sys.argv[1]}: wrote {written}/{len(pcm)}, ffmpeg exit {code}, wav {size} bytes, stderr: {err!r}")
