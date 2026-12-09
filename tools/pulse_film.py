"""A short film of the game with its own sound: the car, the road and the music.

    python tools/pulse_film.py <out.mp4> <stage 0-4> <from s> <seconds> [key=value ...]
                               [--music-only] [--sfx-volume X] [--lag S] [--twice] [--peak DB]

The game is stepped at 1/60 s (`--frame-step`), a frame is written every
1/30 s, and the player keeps its whole mix with `--sound-out` (Flint #2067):
under `--frame-step` the mixer runs on the game clock with no device, so the
WAV's sample s is game time s / rate exactly, and a sound a script starts on
a frame begins on that frame's sample (tools/film_sync.py measures it). The
film's sound is cut from the WAV at its first frame's game time, less the lag
below. Filming the same scene twice gives the same samples and frames
(`--twice` films it again and compares).

The lag: drive.rhai's pulse shows the music PULSE_LAG (30 ms) after the mix,
for the sound card a desktop has, because Flint gives a stepped mix no output
latency (`audio_output_latency()` is -1 there). So the whole mix is laid
PULSE_LAG late under the frames: the pulse is on its kick, and every other
sound is as late after its frame as a desktop player hears it. The figure is
read from scripts/drive.rhai. Once Flint reports 0 for a stepped mix the pulse
reads the mixer as it is, and `--lag 0` is the film in step with no trim.

The sound is the game's mix at the game's level: the engine's note, the
tyres, the wind, the other cars coming and going (their own bus under sfx),
the passes and the music, each where the game plays it (a checkpoint chime
only in a run by the rules: an auto_s scene has none). The music is the radio
from the frame drive.rhai started it, at the very mixer position the pulse
read (Kandinski #6). Options:

  --music-only    the sfx bus muted for the run (`--sfx-volume 0`): the game's
                  music alone, as it plays it (the Composition film, which is
                  about the pulse; the other cars' bus is under sfx, so it goes too)
  --sfx-volume X  the sfx bus scaled for the run (a take whose effects clip)
  --lag S         the sound's delay under the picture (default: drive.rhai's PULSE_LAG)
  --twice         film it a second time and compare samples and frames
  --peak DB       the film's ceiling (default -1.0 dBFS): a film whose peak is
                  over it is turned down as a whole, by the measured overshoot
  --keep          keep the frames and sound.wav

Key=value pairs are build_scene.build keywords (pulse=1.0, ap_style=1, ...).
Frames go to snapshots/pulse/film_<name>/ and are removed after the encode
unless --keep. The film's sound is described in <out>.json: peak and RMS of
the filmed span, samples at full scale, the gain applied, and the peak of the
encoded AAC as ffmpeg decodes it.
"""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import build_scene  # noqa: E402
from capture import parse  # noqa: E402

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
PLAYER = os.path.join(ROOT, "engine", "target", "release", "flint-player.exe")
STEP = 1.0 / 60.0
FPS = 30


def pulse_lag():
    """drive.rhai's PULSE_LAG: how late its picture shows the music, s."""
    with open(os.path.join(ROOT, "scripts", "drive.rhai"), encoding="utf-8") as f:
        return float(re.search(r"^const PULSE_LAG = ([0-9.]+);", f.read(), re.M).group(1))


def read_wav(path):
    """The player's WAV (32-bit float, Python's wave module can't): (rate, frames x channels)."""
    with open(path, "rb") as f:
        b = f.read()
    assert b[:4] == b"RIFF" and b[8:12] == b"WAVE", path
    i, fmt, data = 12, None, None
    while i + 8 <= len(b):
        tag, n = b[i:i + 4], struct.unpack("<I", b[i + 4:i + 8])[0]
        if tag == b"fmt ":
            fmt = struct.unpack("<HHIIHH", b[i + 8:i + 24])
        elif tag == b"data":
            data = b[i + 8:i + 8 + n]
        i += 8 + n + (n & 1)
    code, ch, rate, _, _, bits = fmt
    assert code == 3 and bits == 32, f"{path}: not 32-bit float"
    return rate, np.frombuffer(data, "<f4").reshape(-1, ch)


def db(x):
    return 20.0 * np.log10(max(float(x), 1e-12))


def decoded_peak(mp4):
    """The encoded film's sound as ffmpeg decodes it, cut to the container's duration."""
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", mp4],
                               capture_output=True, text=True, check=True).stdout)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", mp4, "-vn", "-f", "f32le", "-ac", "2", "-ar", "48000", "-"],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(raw, "<f4")[: int(dur * 48000) * 2]
    return float(np.abs(a).max()) if a.size else 0.0


def run(scene, frames, t0, secs, vol):
    shutil.rmtree(frames, ignore_errors=True)
    os.makedirs(frames)
    wav = os.path.join(frames, "sound.wav")
    cmd = [PLAYER, scene, "--schemas", "engine/schemas", "--schemas", "schemas", "--no-activate",
           "--pixels-per-point", "1", "--frame-step", repr(STEP),
           "--screenshot", os.path.join(frames, "f.png"), "--screenshot-at", repr(t0),
           "--screenshot-every", repr(1.0 / FPS), "--exit-after", repr(t0 + secs + 0.05),
           "--sound-out", wav] + vol
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, RUST_LOG="warn,script=info,report=info"))
    for line in (p.stdout + p.stderr).splitlines():
        if ("ERROR" in line or "rror:" in line) and "no errors" not in line:
            print(line[-200:])
        elif "[sound]" in line:
            print("  " + line[line.index("[sound]"):][:160])
    if p.returncode != 0 or not os.path.exists(wav):
        sys.exit(f"the player failed (exit {p.returncode}), or wrote no {wav}")
    pngs = sorted(f for f in os.listdir(frames) if f.endswith(".png"))
    return wav, pngs


def film(out, stage, t0, secs, kw, music_only=False, sfx=None, lag=None, twice=False, peak_db=-1.0, keep=False):
    lag = pulse_lag() if lag is None else lag
    assert t0 >= lag, "the film must start after its sound's lag"
    name = os.path.splitext(os.path.basename(out))[0]
    base = os.path.join(ROOT, "snapshots", "pulse", f"film_{name}")
    scene = os.path.join(ROOT, "scenes", f"_film_{name}.scene.toml")
    with open(scene, "w", newline="\n", encoding="utf-8") as f:
        f.write(build_scene.build(autopilot=True, start_stage=stage, start_speed=70.0, **kw))
    vol = ["--sfx-volume", "0"] if music_only else (["--sfx-volume", repr(sfx)] if sfx is not None else [])
    try:
        wav, pngs = run(scene, base, t0, secs, vol)
        again = run(scene, base + "_2", t0, secs, vol) if twice else None
    finally:
        os.remove(scene)

    n = len(pngs)
    start = int(pngs[0].split("_")[1].split(".")[0])
    rate, mix = read_wav(wav)
    a, b = int(round((t0 - lag) * rate)), int(round((t0 - lag + n / FPS) * rate))
    span = mix[a:b]
    heard = span.shape[0] / rate
    if span.shape[0] < b - a:
        print(f"  the mix ends {(b - a - span.shape[0]) / rate * 1000:.0f} ms before the last frame does: cut to it")
    pk, rms = float(np.abs(span).max()), float(np.sqrt(np.mean(span.astype(np.float64) ** 2)))
    full = int(np.count_nonzero(np.abs(span) >= 1.0))
    info = {"t0": t0, "frames": n, "secs": n / FPS, "rate": rate, "channels": mix.shape[1],
            "heard_secs": heard, "peak_dbfs": round(db(pk), 2), "rms_dbfs": round(db(rms), 2),
            "full_scale_samples": full, "music_only": music_only, "sfx_volume": sfx, "lag_secs": lag}
    if full:
        print(f"  {full} samples at full scale: the mixer clamps at 1.0, and no gain mends a flat top."
              " Film it with a lower --sfx-volume, or mend the game's mix")

    if again is not None:
        wav2, pngs2 = again
        same_wav = open(wav, "rb").read() == open(wav2, "rb").read()
        hashes = lambda d, fs: [hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest() for f in fs]
        h1, h2 = hashes(base, pngs), hashes(base + "_2", pngs2)
        same_frames = sum(x == y for x, y in zip(h1, h2))
        info["twice"] = {"wav_identical": same_wav, "wav_sha256": hashlib.sha256(open(wav, "rb").read()).hexdigest(),
                         "frames_identical": same_frames, "frames": max(len(h1), len(h2))}
        print(f"  filmed twice: the WAV is {'byte-identical' if same_wav else 'DIFFERENT'},"
              f" {same_frames} of {max(len(h1), len(h2))} frames identical")
        if not keep:
            shutil.rmtree(base + "_2", ignore_errors=True)

    # The film's level is the game's, turned down only by what its peak (after
    # AAC, whose ringing adds a little) stands over the ceiling.
    gain = min(0.0, peak_db - 0.3 - db(pk))
    for _ in range(3):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-start_number", str(start),
                        "-i", os.path.join(base, "f_%04d.png"),
                        "-ss", repr(a / rate), "-i", wav,
                        "-t", repr(min(n / FPS, (a + span.shape[0]) / rate - a / rate)),
                        "-af", f"volume={gain:.2f}dB",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "21", "-preset", "slow",
                        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out], check=True)
        enc = db(decoded_peak(out))
        if enc <= peak_db:
            break
        gain -= enc - peak_db + 0.1
    info.update(gain_db=round(gain, 2), encoded_peak_dbfs=round(enc, 2))
    with open(os.path.splitext(out)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
    if not keep:
        shutil.rmtree(base, ignore_errors=True)
    print(f"{out}: {n} frames, {n / FPS:.2f} s from game time {t0}, {os.path.getsize(out) / 1e6:.1f} MB;"
          f" sound {lag * 1000:.0f} ms under the picture, peak {info['peak_dbfs']} dBFS, RMS {info['rms_dbfs']} dBFS, gain {gain:+.2f} dB,"
          f" encoded peak {enc:.2f} dBFS")
    return info


if __name__ == "__main__":
    args, opts, i = sys.argv[1:], {}, 0
    pos = []
    while i < len(args):
        x = args[i]
        if x in ("--music-only", "--twice", "--keep"):
            opts[x[2:].replace("-", "_")] = True
        elif x in ("--sfx-volume", "--peak", "--lag"):
            opts[{"--sfx-volume": "sfx", "--peak": "peak_db", "--lag": "lag"}[x]] = float(args[i + 1])
            i += 1
        else:
            pos.append(x)
        i += 1
    film(os.path.abspath(pos[0]), int(pos[1]), float(pos[2]), float(pos[3]),
         {k: parse(v) for k, v in (x.split("=", 1) for x in pos[4:])}, **opts)
