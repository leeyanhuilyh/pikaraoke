"""Unit tests for the MDX vocal separator, with the model itself stubbed out."""

import hashlib
import io
from unittest.mock import patch

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("onnxruntime")

from pikaraoke.lib import mdx  # pylint: disable=wrong-import-position


@pytest.fixture
def separator():
    with patch("pikaraoke.lib.mdx.ort.InferenceSession"):
        return mdx.MDX("model.onnx", threads=1)


def song(seconds: float) -> np.ndarray:
    """Stereo noise, a length that is not a whole number of model chunks."""
    rng = np.random.default_rng(0)
    return (rng.standard_normal((2, int(seconds * mdx.SAMPLE_RATE))) * 0.1).astype(np.float32)


class TestInstrumental:
    def test_chunks_cover_the_song_exactly_once_and_in_order(self, separator):
        """With no vocals found, every chunk must hand back its slice of the mix untouched:
        any gap, overlap or shift between chunks would show up as a difference."""
        mix = song(17.3)
        silent = lambda spec: np.zeros_like(spec)  # noqa: E731

        with patch.object(separator, "_predict", side_effect=silent):
            out = np.concatenate(list(separator.instrumental(mix)), axis=1)

        assert out.shape == mix.shape
        np.testing.assert_allclose(out, mix, atol=1e-6)

    def test_spectrogram_round_trips_back_to_the_same_audio(self, separator):
        """If the model called everything vocals, the vocals it hands back must be the
        mix itself. Anything else means the spectrogram and its inverse don't match up.

        Tones below the model's 14.7kHz cutoff, since it never sees anything above.
        """
        t = np.arange(int(13.0 * mdx.SAMPLE_RATE)) / mdx.SAMPLE_RATE
        tones = sum(np.sin(2 * np.pi * f * t) / 5 for f in (110, 440, 1250, 3700, 9100))
        mix = np.stack([tones, np.roll(tones, 1000)]).astype(np.float32)

        with patch.object(separator, "_predict", side_effect=lambda spec: spec):
            out = np.concatenate(list(separator.instrumental(mix)), axis=1)

        vocals = (mix - out) / mdx.COMPENSATE
        error = np.sqrt(np.mean((vocals - mix) ** 2) / np.mean(mix**2))
        assert error < 1e-3  # -60dB: inaudible

    def test_yields_chunks_in_playback_order(self, separator):
        """A reader follows the output as it is written, so chunks must arrive in order."""
        mix = np.tile(np.arange(int(12 * mdx.SAMPLE_RATE), dtype=np.float32), (2, 1))
        with patch.object(separator, "_predict", side_effect=lambda spec: np.zeros_like(spec)):
            firsts = [chunk[0, 0] for chunk in separator.instrumental(mix)]
        assert firsts == sorted(firsts)


class TestToPcm16:
    def test_interleaves_left_and_right(self):
        part = np.array([[0.5, -0.5], [0.25, -0.25]], dtype=np.float32)
        samples = np.frombuffer(mdx.to_pcm16(part), dtype="<i2")
        assert list(samples) == [16383, 8191, -16383, -8191]

    def test_clips_rather_than_wrapping_around(self):
        """Removing vocals can push peaks past full scale; wrapping would be a loud click."""
        part = np.array([[1.5], [-1.5]], dtype=np.float32)
        assert list(np.frombuffer(mdx.to_pcm16(part), dtype="<i2")) == [32767, -32767]


class TestEnsureModel:
    def test_reuses_a_model_already_downloaded(self, tmp_path):
        (tmp_path / f"{mdx.MODEL_NAME}.onnx").write_bytes(b"model")
        with patch("pikaraoke.lib.mdx.urllib.request.urlopen") as urlopen:
            assert mdx.ensure_model(str(tmp_path)).endswith(".onnx")
        urlopen.assert_not_called()

    def test_keeps_a_download_that_matches_the_checksum(self, tmp_path):
        data = b"the real model"
        with patch("pikaraoke.lib.mdx.MODEL_SHA256", hashlib.sha256(data).hexdigest()):
            with patch("pikaraoke.lib.mdx.urllib.request.urlopen", return_value=io.BytesIO(data)):
                path = mdx.ensure_model(str(tmp_path))
        with open(path, "rb") as f:
            assert f.read() == data

    def test_rejects_a_download_that_does_not_match(self, tmp_path):
        """A truncated or tampered model must not be cached as if it were the real one."""
        with patch("pikaraoke.lib.mdx.urllib.request.urlopen", return_value=io.BytesIO(b"bad")):
            with pytest.raises(RuntimeError):
                mdx.ensure_model(str(tmp_path))
        assert list(tmp_path.iterdir()) == []


class TestDevice:
    @staticmethod
    def _session(first_provider):
        session = patch("pikaraoke.lib.mdx.ort.InferenceSession")
        mock = session.start()
        mock.return_value.get_providers.return_value = [first_provider, "CPUExecutionProvider"]
        return session, mock

    def test_the_graphics_chip_is_asked_for_first_with_the_cpu_behind_it(self):
        session, mock = self._session("DmlExecutionProvider")
        try:
            separator = mdx.MDX("model.onnx", threads=2, device=mdx.GPU)
        finally:
            session.stop()
        assert mock.call_args.kwargs["providers"] == [
            "DmlExecutionProvider",
            "CPUExecutionProvider",
        ]
        assert separator.device == mdx.GPU

    def test_reports_the_cpu_when_onnxruntime_fell_back_to_it(self):
        """onnxruntime drops a provider it can't start without an error."""
        session, _mock = self._session("CPUExecutionProvider")
        try:
            separator = mdx.MDX("model.onnx", threads=2, device=mdx.GPU)
        finally:
            session.stop()
        assert separator.device == mdx.CPU

    def test_the_cpu_alone_by_default(self):
        session, mock = self._session("CPUExecutionProvider")
        try:
            mdx.MDX("model.onnx", threads=2)
        finally:
            session.stop()
        assert mock.call_args.kwargs["providers"] == ["CPUExecutionProvider"]


class TestBenchmark:
    @staticmethod
    def _setup(device, threads, speed, vocals):
        return {
            "device": device,
            "threads": threads,
            "load_seconds": 0.5,
            "speed": speed,
            "chunk_seconds": 2.0,
            "_vocals": [vocals],
        }

    def _run(self, setups, gpu=None, gpu_on=True):
        reference = np.ones((2, 10), np.float32)

        def time_setup(_model, device, threads, _chunks):
            if device == mdx.GPU:
                return gpu
            return self._setup(mdx.CPU, threads, setups[threads], reference)

        with patch("pikaraoke.lib.mdx._time_setup", side_effect=time_setup):
            with patch("pikaraoke.lib.mdx.gpu_available", return_value=gpu_on):
                with patch("pikaraoke.lib.mdx.default_threads", return_value=4):
                    return mdx.benchmark("model.onnx", None, seconds=12)

    def test_picks_the_fastest_setup(self):
        result = self._run({2: 1.5, 4: 2.5}, gpu_on=False)
        assert (result["device"], result["threads"], result["speed"]) == (mdx.CPU, 4, 2.5)
        assert [s["threads"] for s in result["setups"]] == [2, 4]

    def test_picks_the_graphics_chip_when_faster_and_matching(self):
        gpu = self._setup(mdx.GPU, 4, 6.0, np.ones((2, 10), np.float32) * 1.0001)
        result = self._run({2: 1.5, 4: 2.5}, gpu)
        assert result["device"] == mdx.GPU
        assert result["setups"][-1]["agreement_db"] > mdx.GPU_AGREEMENT_DB

    def test_ignores_a_graphics_chip_whose_output_differs(self):
        gpu = self._setup(mdx.GPU, 4, 6.0, np.zeros((2, 10), np.float32))
        result = self._run({2: 1.5, 4: 2.5}, gpu)
        assert result["device"] == mdx.CPU

    def test_a_graphics_chip_that_fell_back_to_the_cpu_is_not_listed(self):
        gpu = self._setup(mdx.CPU, 4, 2.4, np.ones((2, 10), np.float32))
        result = self._run({2: 1.5, 4: 2.5}, gpu)
        assert len(result["setups"]) == 2

    def test_head_start_counts_loading_and_the_chunks_to_fifteen_seconds(self):
        """The track grows a whole ~5.8 s chunk at a time, so 15 s takes three."""
        result = self._run({2: 1.5, 4: 2.5}, gpu_on=False)
        assert result["head_start_seconds"] == 0.5 + 3 * 2.0

    def test_times_real_separation_on_a_tiny_model(self, separator):
        """The setup timing itself, with the model's maths replaced by a no-op."""
        chunk = np.zeros((2, separator.chunk), np.float32)
        with patch("pikaraoke.lib.mdx.MDX", return_value=separator):
            with patch.object(separator, "_predict", side_effect=lambda spec: spec):
                separator.device = mdx.CPU
                result = mdx._time_setup("model.onnx", mdx.CPU, 1, [chunk, chunk])
        assert result["speed"] > 0
        assert len(result["_vocals"]) == 2


class TestVocalSpan:
    @staticmethod
    def singing(*parts: tuple[float, float], seconds: float = 30, rate: int = 8000) -> np.ndarray:
        """Stereo hiss as quiet as what is left of the instruments, louder in each part."""
        voice = np.random.default_rng(0).standard_normal((2, int(seconds * rate))) * 0.003
        for start, end in parts:
            voice[:, int(start * rate) : int(end * rate)] *= 50
        return voice.astype(np.float32)

    def test_finds_the_first_and_last_sound(self):
        span = mdx.VocalSpan(8000)
        span.add(self.singing((5, 8), (12, 24)))
        assert span.find() == pytest.approx((5, 24), abs=0.1)

    def test_grows_a_piece_at_a_time(self):
        voice = self.singing((5, 8), (12, 24))
        span = mdx.VocalSpan(8000)
        found = []
        for start in range(0, voice.shape[1], 33333):
            span.add(voice[:, start : start + 33333])
            found.append(span.find())
        assert found[0] is None
        assert {round(f[0]) for f in found if f} == {5}
        assert found[-1] == pytest.approx((5, 24), abs=0.1)

    def test_a_click_is_not_singing(self):
        span = mdx.VocalSpan(8000)
        span.add(self.singing((1, 1.1), (12, 24), (28, 28.1)))
        assert span.find() == pytest.approx((12, 24), abs=0.1)

    def test_no_singing_at_all(self):
        span = mdx.VocalSpan(8000)
        span.add(self.singing())
        assert span.find() is None
