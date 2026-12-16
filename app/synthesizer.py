"""Studio-quality multi-instrument polyphonic synthesizer (WAV & MP3 export).

Uses physically inspired harmonic synthesis, realistic instrument envelopes,
stereo placement, concert-hall reverb, and peak limiting — fast and zero external DLLs.
"""

from __future__ import annotations

import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, fftconvolve, lfilter

from app.music_processor import NoteEvent

SAMPLE_RATE = 44100


INSTRUMENT_CATALOG = [
    {"id": "piano", "name": "Concert Grand Piano", "description": "Warm acoustic grand with hammer resonance"},
    {"id": "electric_piano", "name": "Rhodes Electric Piano", "description": "Vintage bell-tine electric piano"},
    {"id": "strings", "name": "Warm Strings Ensemble", "description": "Lush orchestral bowed strings"},
    {"id": "guitar", "name": "Acoustic Nylon Guitar", "description": "Plucked classical guitar with wood body"},
    {"id": "flute", "name": "Concert Flute", "description": "Airy woodwind with gentle vibrato"},
    {"id": "organ", "name": "Cathedral Pipe Organ", "description": "Rich harmonic organ stops"},
    {"id": "harpsichord", "name": "Baroque Harpsichord", "description": "Crisp plucked baroque keyboard"},
]


def _midi_to_freq(midi_note: int) -> float:
    return 440.0 * (2.0 ** ((midi_note - 69) / 12.0))


def _synth_piano_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Physically inspired acoustic grand piano voice."""
    release_sec = min(0.55, 0.22 + 120.0 / max(freq, 55.0))
    total_sec = dur_sec + release_sec
    n_samples = max(1, int(total_sec * sr))
    t = np.arange(n_samples, dtype=np.float32) / sr

    # Piano string stiffness inharmonicity coefficient (higher for treble)
    inharmonicity = 0.00012 * (freq / 261.63) ** 0.7
    nyquist = sr * 0.45

    # Brightness scales with velocity & pitch register
    max_harmonics = min(14, max(4, int(nyquist / max(freq, 27.5))))
    register_scale = max(0.35, min(1.8, 261.63 / max(freq, 40.0)))

    signal = np.zeros(n_samples, dtype=np.float32)
    base_decay = (0.75 + 1.65 * register_scale)

    for k in range(1, max_harmonics + 1):
        h_freq = freq * k * math.sqrt(1.0 + inharmonicity * k * k)
        if h_freq >= nyquist:
            break
        # Harmonic amplitude roll-off (brighter on harder strikes)
        amp = (1.0 / (k ** (1.28 - 0.35 * velocity))) * (1.0 if k != 7 else 0.35)
        # Higher harmonics decay significantly faster than fundamental
        h_decay = base_decay / (k ** 0.85)
        env = np.exp(-t / max(0.06, h_decay))
        # Slight detuned unison string pair for natural chorus warmth
        phase1 = 2.0 * np.pi * h_freq * t
        if k <= 4:
            detune = 1.0 + 0.00045 * (1 if k % 2 == 0 else -1)
            wave = 0.65 * np.sin(phase1) + 0.35 * np.sin(phase1 * detune)
        else:
            wave = np.sin(phase1)
        signal += (amp * env * wave).astype(np.float32)

    # Soft felt hammer attack transient (filtered short burst)
    attack_len = min(n_samples, int(0.012 * sr))
    if attack_len > 8:
        rng = np.random.default_rng(int(freq * 100) & 0xFFFF)
        noise = rng.standard_normal(attack_len).astype(np.float32)
        b, a = butter(2, min(0.85, (freq * 3.5) / (sr * 0.5)), btype="low")
        hammer = lfilter(b, a, noise).astype(np.float32)
        hammer_env = np.exp(-np.linspace(0, 6.0, attack_len, dtype=np.float32))
        signal[:attack_len] += hammer * hammer_env * (0.14 * velocity)

    # Fast key-down attack ramp + damper release envelope
    env_amp = np.ones(n_samples, dtype=np.float32)
    atk_samples = max(1, int(0.004 * sr))
    env_amp[:atk_samples] = np.linspace(0.0, 1.0, atk_samples, dtype=np.float32)

    rel_start = min(n_samples - 1, int(dur_sec * sr))
    rel_len = n_samples - rel_start
    if rel_len > 1:
        env_amp[rel_start:] = np.exp(-np.linspace(0.0, 5.5, rel_len, dtype=np.float32))

    return signal * env_amp * (0.36 * velocity)


def _synth_electric_piano_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Warm Rhodes-style electric piano with bell tine attack."""
    release_sec = 0.32
    n_samples = max(1, int((dur_sec + release_sec) * sr))
    t = np.arange(n_samples, dtype=np.float32) / sr

    # Fundamental + warm 2nd/3rd + quick metallic bell tine overtone
    fund = np.sin(2 * np.pi * freq * t) * np.exp(-t / 1.9)
    h2 = 0.28 * np.sin(2 * np.pi * freq * 2.0 * t) * np.exp(-t / 0.85)
    h3 = 0.10 * np.sin(2 * np.pi * freq * 3.0 * t) * np.exp(-t / 0.45)
    tine = (0.24 * velocity) * np.sin(2 * np.pi * freq * 7.02 * t) * np.exp(-t / 0.055)

    # Gentle vintage tremolo
    trem = 1.0 - 0.08 * (0.5 + 0.5 * np.sin(2 * np.pi * 4.6 * t))
    sig = (fund + h2 + h3 + tine) * trem

    env = np.ones(n_samples, dtype=np.float32)
    atk = max(1, int(0.005 * sr))
    env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32)
    rel_start = min(n_samples - 1, int(dur_sec * sr))
    if n_samples - rel_start > 1:
        env[rel_start:] = np.exp(-np.linspace(0.0, 5.0, n_samples - rel_start, dtype=np.float32))
    return (sig * env * (0.34 * velocity)).astype(np.float32)


def _synth_strings_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Lush ensemble strings with slow bow attack, chorus detuning & vibrato."""
    release_sec = 0.45
    n_samples = max(1, int((dur_sec + release_sec) * sr))
    t = np.arange(n_samples, dtype=np.float32) / sr

    # Delayed subtle vibrato
    vib_depth = 0.0035 * np.clip((t - 0.18) / 0.35, 0.0, 1.0)
    vib_phase = vib_depth * np.sin(2 * np.pi * 5.2 * t)

    nyquist = sr * 0.42
    signal = np.zeros(n_samples, dtype=np.float32)
    for detune in (-0.003, 0.0, 0.0032):
        f_voice = freq * (1.0 + detune)
        phase_base = 2 * np.pi * f_voice * t + 2 * np.pi * f_voice * vib_phase / (2 * np.pi * 5.2)
        for k in range(1, 9):
            if f_voice * k >= nyquist:
                break
            amp = (1.0 / (k ** 1.15)) * (0.85 if k % 2 == 0 else 1.0)
            signal += (amp * np.sin(k * phase_base)).astype(np.float32)
    signal /= 3.0

    # Smooth bow attack & release
    env = np.ones(n_samples, dtype=np.float32)
    atk = min(n_samples, max(1, int(min(0.14, dur_sec * 0.4) * sr)))
    env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32) ** 1.4
    rel_start = min(n_samples - 1, int(dur_sec * sr))
    if n_samples - rel_start > 1:
        env[rel_start:] = np.exp(-np.linspace(0.0, 5.2, n_samples - rel_start, dtype=np.float32))
    return (signal * env * (0.28 * velocity)).astype(np.float32)


def _synth_guitar_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Karplus-Strong plucked acoustic nylon guitar model."""
    release_sec = 0.45
    n_samples = max(1, int((dur_sec + release_sec) * sr))
    period = max(2, int(round(sr / max(freq, 40.0))))

    rng = np.random.default_rng(int(freq * 37) & 0xFFFF)
    # Warm low-passed pluck excitation
    exc = rng.uniform(-1.0, 1.0, period).astype(np.float32)
    b, a = butter(2, min(0.8, (1800.0 + 2500.0 * velocity) / (sr * 0.5)), btype="low")
    exc = lfilter(b, a, exc).astype(np.float32)
    exc -= np.mean(exc)

    # Fast vectorized Karplus-Strong approximation via damped harmonic comb + pluck burst
    t = np.arange(n_samples, dtype=np.float32) / sr
    nyquist = sr * 0.44
    signal = np.zeros(n_samples, dtype=np.float32)
    for k in range(1, 11):
        if freq * k >= nyquist:
            break
        # Pluck position at ~1/5 of string softens every 5th harmonic
        pluck_factor = abs(math.sin(math.pi * k * 0.21))
        amp = (pluck_factor + 0.15) / (k ** 1.25)
        decay = 1.4 / (k ** 0.95)
        signal += (amp * np.exp(-t / max(0.04, decay)) * np.sin(2 * np.pi * freq * k * t)).astype(np.float32)

    # Blend short filtered pluck attack
    plen = min(n_samples, period * 2)
    exc_rep = np.tile(exc, 2)[:plen]
    signal[:plen] += exc_rep * np.exp(-np.linspace(0, 5.0, plen, dtype=np.float32)) * 0.35

    env = np.ones(n_samples, dtype=np.float32)
    atk = max(1, int(0.003 * sr))
    env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32)
    rel_start = min(n_samples - 1, int(dur_sec * sr))
    if n_samples - rel_start > 1:
        env[rel_start:] = np.exp(-np.linspace(0.0, 4.5, n_samples - rel_start, dtype=np.float32))
    return (signal * env * (0.36 * velocity)).astype(np.float32)


def _synth_flute_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Airy concert flute with breath chiff and delayed vibrato."""
    release_sec = 0.18
    n_samples = max(1, int((dur_sec + release_sec) * sr))
    t = np.arange(n_samples, dtype=np.float32) / sr

    vib = 0.005 * np.clip((t - 0.15) / 0.25, 0.0, 1.0) * np.sin(2 * np.pi * 5.6 * t)
    phase = 2 * np.pi * freq * t + (freq * vib / 5.6)

    sig = (
        1.0 * np.sin(phase)
        + 0.28 * np.sin(2 * phase)
        + 0.08 * np.sin(3 * phase)
        + 0.03 * np.sin(4 * phase)
    ).astype(np.float32)

    # Subtle breath chiff on note onset
    rng = np.random.default_rng(int(freq * 19) & 0xFFFF)
    noise = rng.standard_normal(n_samples).astype(np.float32)
    lo = max(0.01, min(0.85, (freq * 0.8) / (sr * 0.5)))
    hi = max(lo + 0.02, min(0.92, (freq * 2.8) / (sr * 0.5)))
    b, a = butter(2, [lo, hi], btype="band")
    breath = lfilter(b, a, noise).astype(np.float32)
    breath_env = 0.05 + 0.14 * np.exp(-t / 0.04)
    sig += breath * breath_env

    env = np.ones(n_samples, dtype=np.float32)
    atk = min(n_samples, max(1, int(0.045 * sr)))
    env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32) ** 1.2
    rel_start = min(n_samples - 1, int(dur_sec * sr))
    if n_samples - rel_start > 1:
        env[rel_start:] = np.exp(-np.linspace(0.0, 6.0, n_samples - rel_start, dtype=np.float32))
    return (sig * env * (0.30 * velocity)).astype(np.float32)


def _synth_organ_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Rich pipe organ registration (8' + 4' + 2-2/3' + 2')."""
    release_sec = 0.24
    n_samples = max(1, int((dur_sec + release_sec) * sr))
    t = np.arange(n_samples, dtype=np.float32) / sr
    nyquist = sr * 0.44

    stops = [(1.0, 0.85), (2.0, 0.55), (3.0, 0.28), (4.0, 0.22), (6.0, 0.10), (8.0, 0.06)]
    sig = np.zeros(n_samples, dtype=np.float32)
    for mult, amp in stops:
        if freq * mult < nyquist:
            sig += (amp * np.sin(2 * np.pi * freq * mult * t)).astype(np.float32)

    env = np.ones(n_samples, dtype=np.float32)
    atk = max(1, int(0.022 * sr))
    env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32)
    rel_start = min(n_samples - 1, int(dur_sec * sr))
    if n_samples - rel_start > 1:
        env[rel_start:] = np.exp(-np.linspace(0.0, 6.5, n_samples - rel_start, dtype=np.float32))
    return (sig * env * (0.24 * velocity)).astype(np.float32)


def _synth_harpsichord_note(freq: float, dur_sec: float, velocity: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Crisp baroque harpsichord with bright plucked harmonics."""
    release_sec = 0.18
    n_samples = max(1, int((dur_sec + release_sec) * sr))
    t = np.arange(n_samples, dtype=np.float32) / sr
    nyquist = sr * 0.45

    sig = np.zeros(n_samples, dtype=np.float32)
    for k in range(1, 16):
        if freq * k >= nyquist:
            break
        amp = 1.0 / (k ** 0.88)
        decay = 0.65 / (k ** 0.65)
        sig += (amp * np.exp(-t / max(0.03, decay)) * np.sin(2 * np.pi * freq * k * t)).astype(np.float32)

    env = np.ones(n_samples, dtype=np.float32)
    atk = max(1, int(0.002 * sr))
    env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32)
    rel_start = min(n_samples - 1, int(dur_sec * sr))
    if n_samples - rel_start > 1:
        env[rel_start:] = np.exp(-np.linspace(0.0, 7.0, n_samples - rel_start, dtype=np.float32))
    return (sig * env * (0.28 * velocity)).astype(np.float32)


_SYNTH_MAP = {
    "piano": _synth_piano_note,
    "electric_piano": _synth_electric_piano_note,
    "strings": _synth_strings_note,
    "guitar": _synth_guitar_note,
    "flute": _synth_flute_note,
    "organ": _synth_organ_note,
    "harpsichord": _synth_harpsichord_note,
}


def _apply_stereo_reverb(stereo: np.ndarray, wet: float = 0.22, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Apply a warm algorithmic concert-hall stereo impulse response via FFT convolution."""
    ir_len = int(1.35 * sr)
    t = np.arange(ir_len, dtype=np.float32) / sr
    rng = np.random.default_rng(42)

    # Exponentially decaying diffused stereo noise with early reflections
    decay = np.exp(-t * 3.4).astype(np.float32)
    ir_l = rng.standard_normal(ir_len).astype(np.float32) * decay
    ir_r = rng.standard_normal(ir_len).astype(np.float32) * decay

    # Low-pass damp the reverb tail so it sounds warm like wood & concert hall walls
    b, a = butter(2, 4200.0 / (sr * 0.5), btype="low")
    ir_l = lfilter(b, a, ir_l).astype(np.float32)
    ir_r = lfilter(b, a, ir_r).astype(np.float32)

    # Normalize IR energy
    norm = max(1e-6, float(np.sqrt(np.sum(ir_l ** 2))))
    ir_l /= norm
    ir_r /= norm

    wet_l = fftconvolve(stereo[:, 0], ir_l, mode="full")[: stereo.shape[0]]
    wet_r = fftconvolve(stereo[:, 1], ir_r, mode="full")[: stereo.shape[0]]
    out = np.empty_like(stereo)
    out[:, 0] = (1.0 - wet) * stereo[:, 0] + wet * wet_l
    out[:, 1] = (1.0 - wet) * stereo[:, 1] + wet * wet_r
    return out


def render_audio_files(
    notes: list[NoteEvent],
    output_wav_path: Path,
    output_mp3_path: Path | None = None,
    tempo_bpm: float = 100.0,
    transpose: int = 0,
    instrument_name: str = "piano",
    reverb: bool = True,
) -> tuple[Path, Path | None, float]:
    """Synthesize NoteEvents into a stereo WAV (and optionally MP3 via ffmpeg).

    Returns (wav_path, mp3_path_or_None, duration_seconds).
    """
    bpm = max(25.0, min(280.0, float(tempo_bpm)))
    sec_per_beat = 60.0 / bpm
    synth_fn = _SYNTH_MAP.get(instrument_name, _synth_piano_note)

    if not notes:
        # 1 second of silence so audio players never break on empty scores
        total_samples = SAMPLE_RATE
        stereo = np.zeros((total_samples, 2), dtype=np.float32)
    else:
        max_end_sec = max((n.onset_beats + n.duration_beats) * sec_per_beat for n in notes)
        tail_sec = 1.6 if reverb else 0.7
        total_samples = int(math.ceil((max_end_sec + tail_sec) * SAMPLE_RATE))
        stereo = np.zeros((total_samples, 2), dtype=np.float32)

        for n in notes:
            midi_val = int(max(21, min(108, n.midi + transpose)))
            freq = _midi_to_freq(midi_val)
            onset_sec = n.onset_beats * sec_per_beat
            dur_sec = max(0.05, n.duration_beats * sec_per_beat)
            vel = max(0.15, min(1.0, n.velocity / 127.0))

            voice = synth_fn(freq, dur_sec, vel, SAMPLE_RATE)

            # Natural stereo image: bass slightly left (-0.32), treble slightly right (+0.32)
            pan = float(np.clip((midi_val - 60) / 36.0, -1.0, 1.0)) * 0.32
            gain_l = math.cos((pan + 1.0) * math.pi * 0.25)
            gain_r = math.sin((pan + 1.0) * math.pi * 0.25)

            start_idx = int(round(onset_sec * SAMPLE_RATE))
            end_idx = min(total_samples, start_idx + len(voice))
            seg_len = end_idx - start_idx
            if seg_len > 0:
                stereo[start_idx:end_idx, 0] += voice[:seg_len] * gain_l
                stereo[start_idx:end_idx, 1] += voice[:seg_len] * gain_r

        if reverb:
            stereo = _apply_stereo_reverb(stereo, wet=0.22, sr=SAMPLE_RATE)

        # Gentle soft-knee limiting & peak normalization to -1 dBFS (~0.89)
        peak = float(np.max(np.abs(stereo)))
        if peak > 1e-6:
            # Soft tanh saturation only if peaks exceed 1.0 before scaling
            if peak > 1.0:
                stereo = np.tanh(stereo / (peak * 0.75)) * 0.92
                peak = float(np.max(np.abs(stereo)))
            stereo = stereo * (0.89 / peak)

    output_wav_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(output_wav_path), stereo, SAMPLE_RATE, subtype="PCM_16")
    duration_sec = round(len(stereo) / SAMPLE_RATE, 3)

    actual_mp3: Path | None = None
    if output_mp3_path is not None:
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            output_mp3_path.parent.mkdir(parents=True, exist_ok=True)
            res = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(output_wav_path),
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    str(output_mp3_path),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and output_mp3_path.exists():
                actual_mp3 = output_mp3_path

    return output_wav_path, actual_mp3, duration_sec
