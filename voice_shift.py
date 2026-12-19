# /// script
# requires-python = ">=3.10"
# dependencies = ["praat-parselmouth"]
# ///
# See THIRD_PARTY_NOTICES.md for the upstream MIT notice.
"""Measure median voice pitch or adjust pitch and formants in a local audio file.

    uv run voice_shift.py f0 clip.wav
    uv run voice_shift.py shift clip.wav adjusted.wav --formant 1.06 --pitch 1.08

--formant multiplies the formant frequencies. Use --pitch for a pitch ratio or
--f0 for a target frequency in Hz; with neither, keep the median pitch.
"""
import argparse
import math
from statistics import median

import parselmouth
from parselmouth.praat import call


def median_f0(snd, floor=60, ceiling=500):
    v = sorted(x for x in snd.to_pitch(pitch_floor=floor, pitch_ceiling=ceiling).selected_array["frequency"] if x > 0)
    return median(v) if v else 0.0


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    return number


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("f0")
    f.add_argument("files", nargs="+")
    s = sub.add_parser("shift")
    s.add_argument("src")
    s.add_argument("out")
    s.add_argument("--formant", type=positive, required=True, help="formant shift ratio, e.g. 1.06 or 0.94")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--pitch", type=positive, help="median F0 ratio, e.g. 1.08")
    g.add_argument("--f0", type=positive, help="new median F0 in Hz")
    s.add_argument("--range", type=positive, default=1.0, help="pitch range factor")
    a = p.parse_args()

    if a.cmd == "f0":
        for fn in a.files:
            snd = parselmouth.Sound(fn)
            print(f"{fn}\t{snd.duration:.2f} s\tmedian F0 {median_f0(snd):.0f} Hz")
        return
    snd = parselmouth.Sound(a.src)
    before = median_f0(snd)
    target = a.f0 or (before * a.pitch if a.pitch else 0)  # 0 = keep the pitch median
    out = call(snd, "Change gender", 75, 500, a.formant, target, a.range, 1.0)
    out.save(a.out, "WAV")
    print(f"{a.out}\tmedian F0 {before:.0f} -> {median_f0(out):.0f} Hz\tformant x{a.formant}")


if __name__ == "__main__":
    main()
