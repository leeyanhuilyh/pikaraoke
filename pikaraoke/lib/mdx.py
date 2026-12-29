"""Vocal removal with the UVR MDX-Net model UVR_MDXNET_9482, via onnxruntime.

Runs as its own process (``python -m pikaraoke.lib.mdx``) so separation stays
off the web server's event loop and can be given a lower CPU priority. Needs
numpy and onnxruntime from the optional vocal-separation dependency group,
which is why the app never imports this module, only runs it.

The output is raw PCM in ffmpeg.PCM_FORMAT, appended one model chunk at a
time, so a reader can follow it while it is still being written.
"""

import argparse
import hashlib
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request

import certifi
import numpy as np
import onnxruntime as ort
import psutil

from pikaraoke.lib.ffmpeg import PCM_CHANNELS, PCM_SAMPLE_RATE

SAMPLE_RATE = PCM_SAMPLE_RATE
CHANNELS = PCM_CHANNELS

MODEL_NAME = "UVR_MDXNET_9482"
MODEL_URL = (
    "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/"
    f"{MODEL_NAME}.onnx"
)
MODEL_SHA256 = "f4f365207c56deb115bceedff3ad8fe98a751c745f9e370cecec6226b8b47184"

# This model's settings, from UVR's model_data.json (keyed by an md5 of the
# file's last 10MB). The network was trained on spectrograms made exactly
# this way, so none of these can be changed independently.
N_FFT = 6144
HOP = 1024
DIM_F = 2048
DIM_T = 256
COMPENSATE = 1.035  # the model's output runs slightly quiet

CPU = "cpu"
# The graphics chip, through DirectML: in the onnxruntime-directml package the
# Windows build ships, on any DirectX 12 GPU (Intel, AMD or NVIDIA).
GPU = "gpu"
_PROVIDERS = {CPU: "CPUExecutionProvider", GPU: "DmlExecutionProvider"}

# How much audio the benchmark times each setup on: a few model chunks.
BENCHMARK_SECONDS = 30
# The graphics chip only counts as matching the CPU above this: its maths isn't
# bit-identical, but anything near this is inaudible.
GPU_AGREEMENT_DB = 40
# What the app wants ready before a song starts, so vocals can be off from the
# first bar (vocal_separator.VOCALS_OFF_MARGIN_SECONDS).
HEAD_START_SECONDS = 15


def default_threads() -> int:
    """Every physical core: separation is by far the app's heaviest work, and it
    runs below normal priority, so playback still comes first."""
    return psutil.cpu_count(logical=False) or os.cpu_count() or 1


def gpu_available() -> bool:
    return _PROVIDERS[GPU] in ort.get_available_providers()


def ensure_model(model_dir: str) -> str:
    """Path to the model, downloading and checksumming it on first use."""
    path = os.path.join(model_dir, f"{MODEL_NAME}.onnx")
    if os.path.exists(path):
        return path
    os.makedirs(model_dir, exist_ok=True)
    partial = path + ".part"
    print(f"Downloading {MODEL_NAME} model", file=sys.stderr)
    # certifi's roots on top of the system's: Windows only adds a root to its
    # store when something asks for it, which Python never does, so a fresh laptop
    # fails GitHub's certificate with "unable to get issuer certificate".
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    with (
        urllib.request.urlopen(MODEL_URL, timeout=60, context=context) as response,
        open(partial, "wb") as f,
    ):
        digest = hashlib.sha256()
        while block := response.read(1 << 20):
            digest.update(block)
            f.write(block)
    if digest.hexdigest() != MODEL_SHA256:
        os.remove(partial)
        raise RuntimeError(f"Downloaded {MODEL_NAME} does not match its expected checksum")
    os.replace(partial, path)
    return path


class MDX:
    """One loaded MDX-Net model, separating audio a chunk at a time."""

    def __init__(self, model_path: str, threads: int, device: str = CPU) -> None:
        self.chunk = HOP * (DIM_T - 1)
        # STFT edges are unreliable, so each chunk overlaps its neighbours by
        # this much on both sides and only its middle is kept.
        self.trim = N_FFT // 2
        self.step = self.chunk - 2 * self.trim
        n = np.arange(N_FFT)
        # Periodic Hann, as torch.hann_window used in training.
        self.window = (0.5 - 0.5 * np.cos(2 * np.pi * n / N_FFT)).astype(np.float32)
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        # The default memory pool keeps every chunk's peak working memory
        # reserved, nearly doubling peak RAM for no speed gain.
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        providers = [_PROVIDERS[CPU]]
        if device == GPU:
            # DirectML needs its operators run one at a time.
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            providers.insert(0, _PROVIDERS[GPU])
        self.session = ort.InferenceSession(model_path, options, providers=providers)
        # onnxruntime quietly falls back to the CPU when the GPU can't be used.
        self.device = GPU if self.session.get_providers()[0] == _PROVIDERS[GPU] else CPU
        self.input_name = self.session.get_inputs()[0].name

    def _spectrogram(self, wave: np.ndarray) -> np.ndarray:
        """(2, chunk) -> (1, 4, DIM_F, DIM_T): left and right, each as real and imaginary planes.

        Matches torch.stft with center=True, which the model was trained on.
        """
        pad = N_FFT // 2
        wave = np.pad(wave, ((0, 0), (pad, pad)), mode="reflect")
        frames = 1 + (wave.shape[1] - N_FFT) // HOP
        index = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
        spec = np.fft.rfft(wave[:, index] * self.window, axis=-1).transpose(0, 2, 1)[:, :DIM_F]
        return np.stack([spec.real, spec.imag], axis=1).reshape(1, 4, DIM_F, frames)

    def _wave(self, spec: np.ndarray) -> np.ndarray:
        """Inverse of _spectrogram: (1, 4, DIM_F, DIM_T) -> (2, chunk)."""
        frames = spec.shape[-1]
        spec = spec.reshape(2, 2, DIM_F, frames)
        full = np.zeros((2, N_FFT // 2 + 1, frames), dtype=np.complex64)
        full[:, :DIM_F] = spec[:, 0] + 1j * spec[:, 1]
        pieces = np.fft.irfft(full.transpose(0, 2, 1), n=N_FFT, axis=-1) * self.window
        out = np.zeros((2, N_FFT + HOP * (frames - 1)), dtype=np.float32)
        norm = np.zeros(out.shape[1], dtype=np.float32)
        for i in range(frames):
            out[:, i * HOP : i * HOP + N_FFT] += pieces[:, i]
            norm[i * HOP : i * HOP + N_FFT] += self.window**2
        keep = slice(N_FFT // 2, N_FFT // 2 + HOP * (frames - 1))
        return out[:, keep] / np.maximum(norm[keep], 1e-8)

    def _predict(self, spec: np.ndarray) -> np.ndarray:
        return self.session.run(None, {self.input_name: spec})[0]

    def vocals(self, wave: np.ndarray) -> np.ndarray:
        """The model's estimate of the vocals in one chunk-long (2, chunk) piece of audio."""
        return self._wave(self._predict(self._spectrogram(wave)))

    def instrumental(self, mix: np.ndarray):
        """Yield the vocals-removed audio of `mix` (2, N), in order, one chunk at a time.

        The model estimates the vocals, which are then taken away from the mix.
        """
        n = mix.shape[1]
        tail = self.step - n % self.step
        padded = np.pad(mix, ((0, 0), (self.trim, tail + self.trim)))
        for start in range(0, n, self.step):
            wave = padded[:, start : start + self.chunk]
            vocals = self.vocals(wave)[:, self.trim : -self.trim][:, : n - start] * COMPENSATE
            yield mix[:, start : start + vocals.shape[1]] - vocals


class VocalSpan:
    """Finds where the singing starts and ends, from the vocals as they are separated.

    The display that scrolls lyrics needs only the first and the last sound, so
    this goes by loudness alone.
    """

    BLOCK_SECONDS = 0.05
    # Loud enough to be singing: this share of the loud parts, but at least -40dB,
    # which is where what the model leaves of the instruments mostly stays under.
    SHARE = 0.15
    FLOOR = 0.01
    # And for this many blocks out of a stretch, so a click or drum hit doesn't count.
    STRETCH = 10
    NEEDED = 6

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self._block = round(sample_rate * self.BLOCK_SECONDS)
        self._rest = np.zeros(0, np.float32)
        self._loudness = np.zeros(0, np.float32)

    def add(self, vocals: np.ndarray) -> None:
        """Take in the next (channels, N) piece."""
        power = np.concatenate([self._rest, np.mean(vocals**2, axis=0)])
        whole = len(power) // self._block * self._block
        self._rest = power[whole:]
        blocks = np.sqrt(power[:whole].reshape(-1, self._block).mean(axis=1))
        self._loudness = np.concatenate([self._loudness, blocks])

    def find(self) -> tuple[float, float] | None:
        """(first, last) second of singing so far, or None if there was none yet."""
        audible = self._loudness[self._loudness > self.FLOOR]
        if len(audible) < self.NEEDED:
            return None
        loud = self._loudness > max(self.FLOOR, self.SHARE * np.percentile(audible, 90))
        stretches = np.convolve(loud, np.ones(self.STRETCH), mode="valid") >= self.NEEDED
        at = np.flatnonzero(stretches)
        if not len(at):
            return None
        first = at[0] + np.argmax(loud[at[0] :])
        last = at[-1] + self.STRETCH - np.argmax(loud[at[-1] : at[-1] + self.STRETCH][::-1])
        return round(float(first * self.BLOCK_SECONDS), 2), round(
            float(last * self.BLOCK_SECONDS), 2
        )


def measure_span(song: str, no_vocals: str) -> tuple[float, float] | None:
    """The vocal span of a song separated earlier: what differs between it and its track."""
    rate = 8000  # plenty for loudness
    mix = "[1:a]aeval=-val(0)|-val(1):c=same[b];[0:a]aresample=44100,aformat=channel_layouts=stereo[a]"
    cmd = ["ffmpeg", "-v", "error", "-i", song, "-i", no_vocals, "-filter_complex"]
    cmd += [f"{mix};[a][b]amix=inputs=2:normalize=0:duration=shortest"]
    cmd += ["-ac", "1", "-ar", str(rate), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    span = VocalSpan(rate)
    span.add(np.frombuffer(raw, np.float32)[None, :])
    return span.find()


def write_span(path: str, span: tuple[float, float] | None) -> None:
    """Add a line with what is known so far. The app reads the last one."""
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(span) + "\n")


def decode(path: str, start: float = 0, length: float | None = None) -> np.ndarray:
    """Any audio or video file's audio as stereo float32 at 44.1kHz, shaped (2, N).

    `start` and `length` (seconds) take just a section, e.g. for benchmarking.
    """
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}"]
    if length is not None:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-i", path, "-vn", "-ac", str(CHANNELS)]
    cmd += ["-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, CHANNELS).T.copy()


def to_pcm16(part: np.ndarray) -> bytes:
    """(2, N) float audio to interleaved 16-bit PCM bytes, clipping anything out of range."""
    return (np.clip(part.T, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def _time_setup(model: str, device: str, threads: int, chunks: list[np.ndarray]) -> dict:
    """Load the model on one setup and time it on `chunks`, after one to warm up."""
    started = time.monotonic()
    separator = MDX(model, threads, device)
    load_seconds = time.monotonic() - started
    separator.vocals(chunks[0])
    started = time.monotonic()
    vocals = [separator.vocals(chunk) for chunk in chunks]
    elapsed = time.monotonic() - started
    audio = len(chunks) * separator.step / SAMPLE_RATE
    return {
        "device": separator.device,
        "threads": threads,
        "load_seconds": round(load_seconds, 2),
        # Audio seconds separated per second of work: above 1 keeps ahead of playback.
        "speed": round(audio / elapsed, 2),
        "chunk_seconds": round(elapsed / len(chunks), 2),
        "_vocals": vocals,
    }


def _agreement_db(reference: list[np.ndarray], other: list[np.ndarray]) -> float:
    ref = np.concatenate(reference, axis=1)
    diff = ref - np.concatenate(other, axis=1)
    return float(10 * np.log10(np.sum(ref**2) / max(np.sum(diff**2), 1e-20)))


def benchmark(model: str, song: str | None, seconds: float = BENCHMARK_SECONDS) -> dict:
    """Time separation on this machine with each setup it has, and pick the fastest.

    Tries the CPU on half and on all of its physical cores, and the graphics
    chip where there is one, which only counts if its output matches the
    CPU's. Speed barely depends on the music, so without a song it times
    noise. With one, it also times decoding the whole song, which separation
    does before its first chunk.
    """
    decode_seconds = None
    if song:
        started = time.monotonic()
        mix = decode(song)
        decode_seconds = round(time.monotonic() - started, 2)
    else:
        mix = np.random.default_rng(0).uniform(-0.3, 0.3, (CHANNELS, SAMPLE_RATE * 60))
        mix = mix.astype(np.float32)
    chunk = HOP * (DIM_T - 1)
    count = max(2, round(seconds * SAMPLE_RATE / chunk))
    start = max(0, (mix.shape[1] - count * chunk) // 2)
    chunks = [mix[:, start + i * chunk : start + (i + 1) * chunk] for i in range(count)]
    chunks = [c for c in chunks if c.shape[1] == chunk] or [np.zeros((CHANNELS, chunk), np.float32)]

    cores = default_threads()
    results = [_time_setup(model, CPU, t, chunks) for t in sorted({max(1, cores // 2), cores})]
    if gpu_available():
        try:
            gpu = _time_setup(model, GPU, cores, chunks)
        except Exception as e:  # pylint: disable=broad-exception-caught
            # Any GPU driver problem means using the CPU, not failing the benchmark.
            print(f"Graphics chip unusable: {e}", file=sys.stderr)
        else:
            if gpu["device"] == GPU:
                gpu["agreement_db"] = round(
                    _agreement_db(results[-1]["_vocals"], gpu["_vocals"]), 1
                )
                results.append(gpu)
    usable = [r for r in results if r["device"] == CPU or r["agreement_db"] >= GPU_AGREEMENT_DB]
    best = max(usable, key=lambda r: r["speed"])
    for r in results:
        del r["_vocals"]
    # Time to HEAD_START_SECONDS of vocals-removed audio: loading, decoding the
    # song, then whole chunks, since the track grows a chunk at a time.
    step_seconds = (chunk - N_FFT) / SAMPLE_RATE
    chunks_needed = int(np.ceil(HEAD_START_SECONDS / step_seconds))
    head_start = (
        best["load_seconds"] + (decode_seconds or 0) + chunks_needed * best["chunk_seconds"]
    )
    return {
        "device": best["device"],
        "threads": best["threads"],
        "speed": best["speed"],
        "head_start_seconds": round(head_start, 1),
        "decode_seconds": decode_seconds,
        "setups": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Remove the vocals from a song.")
    parser.add_argument("input", nargs="?", help="song file (any format ffmpeg reads)")
    parser.add_argument("output", nargs="?", help="raw 16-bit stereo PCM at 44.1kHz goes here")
    parser.add_argument("--model-dir", required=True, help="where the model is cached")
    parser.add_argument("--threads", type=int, default=default_threads())
    parser.add_argument("--device", choices=(CPU, GPU), default=CPU)
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="time each setup on this machine (on INPUT, or on noise) and print JSON",
    )
    parser.add_argument(
        "--seconds", type=float, default=BENCHMARK_SECONDS, help="audio per benchmark setup"
    )
    parser.add_argument("--span", help="where to write the first and last second of singing")
    parser.add_argument(
        "--measure",
        action="store_true",
        help="only write --span, from INPUT and its vocals-removed track OUTPUT",
    )
    args = parser.parse_args()

    if args.benchmark:
        print(json.dumps(benchmark(ensure_model(args.model_dir), args.input, args.seconds)))
        return
    if not args.input or not args.output:
        parser.error("input and output are required unless --benchmark")

    if args.measure:
        write_span(args.span, measure_span(args.input, args.output))
        return

    separator = MDX(ensure_model(args.model_dir), args.threads, args.device)
    mix = decode(args.input)
    span = VocalSpan()
    done = 0
    with open(args.output, "wb") as out:
        for part in separator.instrumental(mix):
            out.write(to_pcm16(part))
            out.flush()
            if args.span:
                span.add(mix[:, done : done + part.shape[1]] - part)
                write_span(args.span, span.find())
            done += part.shape[1]


if __name__ == "__main__":
    main()
