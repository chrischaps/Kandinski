"""The other cars, heard: one event driven by the autopilot, its mix kept as
a WAV, and every car near the camera logged a frame at a time (drive.rhai's
`TV` lines, written under `telemetry`). What a listener should be able to
tell with eyes shut, measured: a car is ahead (its level rises as it nears),
on which side (the mix's left-right balance follows it), and when it has gone
by (its note falls: the mixer's Doppler, read back with sound_heard_pitch).

    python tools/voices.py [event] [seconds] [--skill S] [--tag NAME] [--shake] [--again]
        event    0-14 (scripts/lib/tour.rhai's order; 100 = HORIZON). Default 12,
                 LAST EXIT: twelve cars, the densest road in the game.
        seconds  game time to play (default 45)
        --inputs "T down KeyD; T up KeyD"   timed inputs (an input script), e.g. into a car
        --again  analyse the last run's log and mix again without playing
        --shake  the autopilot's skill drops to 0.75 and it shaves traffic
                 (ap_style 2), for bumps: the shake's effect on what is heard

Writes snapshots/voices/<tag>.{wav,log,json} and <tag>_*.png:
    _passes.png       each pass: the heard shift against the formula, by distance
    _spectrogram.png  the mix's 500-1500 Hz: the tyres' note bending at each pass
    _sides.png        the mix's left-right balance against the nearest car's side
and prints a table of passes (closing speed, shift coming and going, against
c / (c -+ v)), the voices at once, and the run's [sound] report lines.
"""
import json
import os
import re
import subprocess
import sys
import wave

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import build_scene  # noqa: E402

PLAYER = os.path.join(ROOT, "engine", "target", "release", "flint-player.exe")
OUT = os.path.join(ROOT, "snapshots", "voices")
C = 343.0
FPS = 60


def kv(line, tag):
    body = line.split(f" {tag} ", 1)[1].strip()
    out = {}
    for k, v in re.findall(r"(\w+)=(\S+)", body):
        try:
            out[k] = float(v)
        except ValueError:
            out[k] = v
    return out


def play(event, seconds, tag, skill, style, inputs=""):
    os.makedirs(OUT, exist_ok=True)
    scene = os.path.join(ROOT, "scenes", f"_vo_{tag}.scene.toml")
    with open(scene, "w", newline="\n", encoding="utf-8") as f:
        f.write(build_scene.build(autopilot=True, start_event=event, ap_skill=skill, ap_style=style,
                                  telemetry=True, telemetry_hz=1.0, persist=False))
    wav = os.path.join(OUT, f"{tag}.wav")
    cmd = [PLAYER, scene, "--schemas", "engine/schemas", "--schemas", "schemas", "--no-activate",
           "--width", "320", "--height", "180", "--frame-step", repr(1.0 / FPS),
           "--exit-after", str(seconds), "--sound-out", wav]
    inp = None
    if inputs:
        inp = os.path.join(ROOT, "scenes", f"_vo_{tag}.txt")
        with open(inp, "w", newline="\n") as f:
            f.write("\n".join(x.strip() for x in inputs.split(";")) + "\n")
        cmd += ["--input-script", inp]
    env = dict(os.environ, RUST_LOG="info", FLINT_VSYNC="0", FLINT_PACING="0")
    p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    os.remove(scene)
    if inp:
        os.remove(inp)
    lines = (p.stdout + p.stderr).splitlines()
    with open(os.path.join(OUT, f"{tag}.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(l for l in lines if " TM " not in l))
    return lines, wav


def read_wav(path):
    """The mix: Flint writes 32-bit float WAV. Channels first, and the rate."""
    from scipy.io import wavfile
    sr, x = wavfile.read(path)
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    return x.T, sr


def formula(r_prev, r):
    """The physical shift from the logged positions of the source and the ears
    a frame apart (no smoothing): (c + v_ear toward) / (c - v_source toward)."""
    s0 = np.array([r_prev["sx"], r_prev["sy"], r_prev["sz"]])
    s1 = np.array([r["sx"], r["sy"], r["sz"]])
    e0 = np.array([r_prev["ex"], r_prev["ey"], r_prev["ez"]])
    e1 = np.array([r["ex"], r["ey"], r["ez"]])
    dt = r["t"] - r_prev["t"]
    if dt <= 0:
        return None
    u = e1 - s1
    d = np.linalg.norm(u)
    if d < 1e-3:
        return None
    u /= d                                  # source -> ears
    vs = (s1 - s0) / dt
    ve = (e1 - e0) / dt
    return (C - ve @ u) / (C - vs @ u)


def analyse(lines, wav, tag):
    rows = [kv(l, "TV") for l in lines if " TV " in l]
    sound = [l.split("]", 1)[-1].strip() for l in lines if "[sound]" in l or " sound " in l and "voices" in l]
    by_car = {}
    for r in rows:
        by_car.setdefault(int(r["car"]), []).append(r)
    for rs in by_car.values():
        prev = None
        for r in rs:
            r["shift"] = r["heard"] / r["pitch"] if r["pitch"] > 0 else float("nan")
            r["formula"] = formula(prev, r) if prev is not None and abs(r["t"] - prev["t"] - 1.0 / FPS) < 1e-3 else None
            prev = r
    # passes: the car's rel goes through 0 while driving
    passes = []
    for car, rs in by_car.items():
        for a, b in zip(rs, rs[1:]):
            if b["mode"] != "drive" or abs(b["t"] - a["t"] - 1.0 / FPS) > 1e-3:
                continue
            if (a["rel"] > 0) != (b["rel"] > 0):
                t0 = b["t"]
                closing = b["vp"] - b["v"]
                win = [r for r in rs if abs(r["t"] - t0) < 3.0]
                # coming: 15-45 m from the ears ahead of the pass, going: 12-35 m behind them
                dz = lambda r: r["ez"] - r["sz"]               # + : the car is ahead of the ears
                come = [r["shift"] for r in win if r["t"] < t0 and 15.0 < dz(r) < 45.0]
                go = [r["shift"] for r in win if r["t"] > t0 and -35.0 < dz(r) < -12.0]
                passes.append(dict(car=car, rival=b["rival"] == "true", t=t0, closing=closing,
                                   come=float(np.median(come)) if come else None,
                                   go=float(np.median(go)) if go else None,
                                   come_max=float(np.max(come)) if come else None,
                                   go_min=float(np.min(go)) if go else None,
                                   ideal_come=C / (C - abs(closing)), ideal_go=C / (C + abs(closing)),
                                   side=float(np.sign(b["sx"] - b["ex"]))))
    passes.sort(key=lambda p: p["t"])
    # the shake: how far the heard shift strays from the formula for cars
    # that are not passing (30-110 m ahead), shaking and not
    def stray(sel):
        d = [r["shift"] - r["formula"] for r in rows
             if r["formula"] is not None and r["mode"] == "drive" and 30.0 < r["rel"] < 110.0 and sel(r)]
        return (float(np.sqrt(np.mean(np.square(d)))) if d else None, len(d))
    shake_on, n_on = stray(lambda r: r["shake"] > 0.25)
    shake_off, n_off = stray(lambda r: r["shake"] < 0.02)
    # voices within earshot each frame
    near = {}
    for r in rows:
        if r["mode"] == "drive" and r["vol"] > 0:
            d = np.sqrt((r["sx"] - r["ex"]) ** 2 + (r["sz"] - r["ez"]) ** 2)
            if d < 60.0:
                near[r["t"]] = near.get(r["t"], 0) + 1
    summary = dict(tag=tag, frames=len({r["t"] for r in rows}), passes=passes,
                   shake_stray_rms=shake_on, shake_frames=n_on, calm_stray_rms=shake_off, calm_frames=n_off,
                   most_within_60m=max(near.values()) if near else 0, sound=sound)
    with open(os.path.join(OUT, f"{tag}.json"), "w") as f:
        json.dump(summary, f, indent=1)
    plots(rows, by_car, passes, wav, tag)
    return summary


def plots(rows, by_car, passes, wav, tag):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ink, dim, hot, cool = "#e8e4ff", "#6c6890", "#ff4fa3", "#3ee0ff"
    plt.rcParams.update({"figure.facecolor": "#0b0a14", "axes.facecolor": "#0b0a14", "axes.edgecolor": dim,
                         "axes.labelcolor": ink, "xtick.color": dim, "ytick.color": dim, "text.color": ink,
                         "font.size": 10, "axes.grid": True, "grid.color": "#1e1c30"})
    # passes: shift against distance from the ears, heard and formula
    fig, ax = plt.subplots(figsize=(9, 4.6))
    for p in passes:
        rs = [r for r in by_car[p["car"]] if abs(r["t"] - p["t"]) < 3.0]
        z = [r["ez"] - r["sz"] for r in rs]
        ax.plot(z, [r["shift"] for r in rs], color=hot, lw=1.2, alpha=0.75)
        ax.plot(z, [r["formula"] if r["formula"] is not None else np.nan for r in rs], color=cool, lw=0.8, alpha=0.5)
    ax.axvline(0, color=dim, lw=0.8)
    ax.set_xlim(60, -40)
    ax.set_xlabel("how far ahead of the ears the car is, m  (it comes from the left of the plot)")
    ax.set_ylabel("pitch heard / pitch played")
    ax.plot([], [], color=hot, label="the mixer (sound_heard_pitch)")
    ax.plot([], [], color=cool, label="(c + v ear) / (c - v car), from the logged positions")
    ax.legend(loc="upper right", frameon=False)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, f"{tag}_passes.png"), dpi=130)
    plt.close(fig)

    if not os.path.exists(wav):
        return
    x, sr = read_wav(wav)
    mono = x.mean(axis=0)
    hop, n = 512, 4096
    frames = (mono.size - n) // hop
    w = np.hanning(n)
    S = np.array([np.abs(np.fft.rfft(mono[i * hop:i * hop + n] * w)) for i in range(frames)]).T
    f = np.fft.rfftfreq(n, 1.0 / sr)
    band = (f > 500) & (f < 1500)
    t = (np.arange(frames) * hop + n / 2) / sr
    fig, ax = plt.subplots(figsize=(12, 4.2))
    ax.pcolormesh(t, f[band], 20 * np.log10(S[band] + 1e-9), shading="auto", cmap="magma", vmin=-40, vmax=30)
    for p in passes:
        ax.axvline(p["t"], color=cool, lw=0.6, alpha=0.6)
    ax.set_xlabel("game time, s  (lines: a car passed)")
    ax.set_ylabel("Hz")
    ax.grid(False)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, f"{tag}_spectrogram.png"), dpi=130)
    plt.close(fig)

    # sides: the mix's balance in the tyres' band against the nearest car's side
    if x.shape[0] == 2:
        from numpy.fft import rfft, irfft
        def bandpass(c):
            X = rfft(c)
            ff = np.fft.rfftfreq(c.size, 1.0 / sr)
            X[(ff < 600) | (ff > 2500)] = 0
            return irfft(X, c.size)
        L, R = bandpass(x[0]), bandpass(x[1])
        blk = int(0.05 * sr)
        m = L.size // blk
        lr = 10 * np.log10((R[:m * blk].reshape(m, blk) ** 2).mean(1) + 1e-12) - \
            10 * np.log10((L[:m * blk].reshape(m, blk) ** 2).mean(1) + 1e-12)
        tb = (np.arange(m) + 0.5) * blk / sr
        nearest = {}
        for r in rows:
            d = np.hypot(r["sx"] - r["ex"], r["sz"] - r["ez"])
            if r["mode"] == "drive" and (r["t"] not in nearest or d < nearest[r["t"]][0]):
                nearest[r["t"]] = (d, r["sx"] - r["ex"])
        ts = sorted(nearest)
        fig, ax = plt.subplots(figsize=(12, 3.6))
        ax.plot(tb, lr, color=hot, lw=0.9, label="right minus left, dB (the mix, 600-2500 Hz)")
        ax2 = ax.twinx()
        ax2.plot(ts, [nearest[k][1] for k in ts], color=cool, lw=0.9, label="the nearest car's side, m (+ right)")
        ax2.set_ylim(-16, 16)
        ax.set_ylim(-16, 16)
        ax.set_xlabel("game time, s")
        ax.legend(loc="upper left", frameon=False)
        ax2.legend(loc="upper right", frameon=False)
        fig.tight_layout()
        fig.savefig(os.path.join(OUT, f"{tag}_sides.png"), dpi=130)
        plt.close(fig)


def main(argv):
    flags = {a for a in argv if a.startswith("--")}
    args = [a for a in argv if not a.startswith("--")]
    opts = {}
    for i, a in enumerate(argv):
        if a in ("--skill", "--tag", "--inputs") and i + 1 < len(argv):
            opts[a] = argv[i + 1]
            args.remove(argv[i + 1])
    event = int(args[0]) if args else 12
    seconds = float(args[1]) if len(args) > 1 else 45.0
    shake = "--shake" in flags
    skill = float(opts.get("--skill", 0.75 if shake else 1.0))
    tag = opts.get("--tag", f"e{event:02d}{'_shake' if shake else ''}")
    if "--again" in flags:
        # analyse the last run's log and mix again, without playing
        wav = os.path.join(OUT, f"{tag}.wav")
        with open(os.path.join(OUT, f"{tag}.log"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    else:
        lines, wav = play(event, seconds, tag, skill, 2 if shake else 0, opts.get("--inputs", ""))
    s = analyse(lines, wav, tag)
    print(f"{tag}: {s['frames']} frames logged, {len(s['passes'])} passes, at most {s['most_within_60m']} cars within 60 m")
    print(f"{'t':>7} {'car':>4} {'side':>5} {'closing':>8} {'come':>7} {'ideal':>7} {'go':>7} {'ideal':>7}   (heard shift: median 15-45 m ahead / 12-35 m behind the ears)")
    for p in s["passes"]:
        f = lambda v: f"{v:7.3f}" if v is not None else "      -"
        print(f"{p['t']:7.2f} {p['car']:>4} {'R' if p['side'] > 0 else 'L':>5} {p['closing']:8.1f} {f(p['come'])} {p['ideal_come']:7.3f} {f(p['go'])} {p['ideal_go']:7.3f}")
    print(f"heard against formula, cars 30-110 m ahead: rms {s['calm_stray_rms']} calm ({s['calm_frames']} frames), "
          f"{s['shake_stray_rms']} shaking ({s['shake_frames']} frames)")
    for l in lines:
        if "[sound]" in l:
            print(l.split("]", 1)[-1].strip() if "]" in l else l)


if __name__ == "__main__":
    main(sys.argv[1:])
