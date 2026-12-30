"""Cut sermons out of session recordings, using the pieces listed in a cuts CSV.

Usage: python3 cut_sermons.py data/cuts_1963.csv [episode-name ...]

Each row is one piece (an intro, a sermon, or half of a sermon that runs across
two files). Rows with the same `episode` are joined in order. Times are seconds
into the source recording, expected at work/<source>/source.mp3. Each cut moves
to the quietest moment within SNAP seconds so words are not clipped.
Finished episodes go in work/episodes/. The source recordings are not changed.

Sound cleanup is deliberately gentle: use the channel that has the sound, remove
low rumble, reduce hiss (learned from a pause in the same recording), and set
one steady podcast volume. A row marked `restore`=treble also gets a strong
treble boost, for tapes that were recorded or copied badly muffled. `lift`=T:DB
raises everything before second T by DB decibels, for a tape that fades in.
"""
import array, csv, re, subprocess, sys, tempfile
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent
WORK = ROOT / "work"
SNAP = 0.3      # how far a cut may move, in seconds
GAP = 0.6       # silence after an intro, in seconds
TAPE_GAP = 0.3  # silence where one sermon continues on another tape
TREBLE = "firequalizer=gain='if(lt(f,250),-4,min(25,-4+10*log(f/250)/log(2)))',lowpass=f=3500:p=2,"
LOUDNESS = -16  # usual podcast loudness, in LUFS
DENOISE = 10    # how much hiss to remove, in dB
RATE = 16000


def ff(*args):
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-y", *map(str, args)],
                          check=True, capture_output=True)


def samples(src, start, length):
    x = array.array("h")
    x.frombytes(ff("-ss", start, "-t", length, "-i", src, "-ac", 1, "-ar", RATE, "-f", "s16le", "-").stdout)
    return x


def levels(x, width, step, skip=2):
    """Average power of each window, as (seconds, power)."""
    n, s = int(RATE * width), int(RATE * step)
    return [(i / RATE, sum(v * v for v in x[i:i + n:skip]) * skip / n) for i in range(0, max(1, len(x) - n), s)]


def quietest(src, t):
    start = max(0, t - SNAP)
    return start + min(levels(samples(src, start, 2 * SNAP + 0.15), 0.15, 0.02), key=lambda p: p[1])[0] + 0.075


def noise_spot(src, a, b):
    """A quiet 0.7s pause that is real room noise. Skips the very quietest 1%,
    which can be spots where the tape was stopped."""
    found = sorted((p for p in levels(samples(src, a, b - a), 0.7, 0.1, 16) if p[1] > 100), key=lambda p: p[1])
    return a + found[len(found) // 100][0]


def good_channel(src, a, length):
    vol = [float(re.search(r"mean_volume: (-?[\d.]+)", ff("-ss", a, "-t", min(60, length), "-i", src, "-af",
           f"pan=mono|c0=c{c},volumedetect", "-f", "null", "-").stderr.decode())[1]) for c in (0, 1)]
    return "0.5*c0+0.5*c1" if abs(vol[0] - vol[1]) < 6 else ("c0" if vol[0] > vol[1] else "c1")


def build(name, pieces):
    with tempfile.TemporaryDirectory() as tmp:
        parts = []
        for i, p in enumerate(pieces):
            src = WORK / p["source"] / "source.mp3"
            a, b = quietest(src, float(p["start"])), quietest(src, float(p["end"]))
            size = b - a
            # A short intro may have no clean pause, so listen a little wider.
            wide = 20 if size < 60 else 0
            q = noise_spot(src, max(0, a - wide), b + wide)
            pan = good_channel(src, a, size)
            part = Path(tmp) / f"{i}.wav"
            # Play 2.1s of the pause first so the filter learns the hiss, then trim it off.
            lift = ""
            if p.get("lift"):
                until, db = map(float, p["lift"].split(":"))
                lift = f"volume='if(lt(t,{until - a:.3f}),{10 ** (db / 20):.3f},1)':eval=frame,"
            graph = (f"[0:a]aresample=44100,pan=mono|c0={pan},aloop=loop=2:size=30870,atrim=end=2.1[n];"
                     f"[1:a]aresample=44100,pan=mono|c0={pan}[s];"
                     f"[n][s]concat=n=2:v=0:a=1,highpass=f=80,{TREBLE if p.get('restore') else ''}"
                     f"asendcmd=c='0.1 afftdn sn start; 1.9 afftdn sn stop',afftdn=nr={DENOISE}:nf=-30,"
                     f"atrim=start=2.1,asetpts=PTS-STARTPTS,{lift}"
                     f"afade=t=in:d=0.08,afade=t=out:st={size - 0.15:.3f}:d=0.15")
            ff("-ss", f"{q:.3f}", "-t", 0.7, "-i", src, "-ss", f"{a:.3f}", "-t", f"{size:.3f}", "-i", src,
               "-filter_complex", graph, "-ar", 44100, part)
            log = ff("-i", part, "-af", "ebur128", "-f", "null", "-").stderr.decode()
            gain = LOUDNESS - float(re.findall(r"I:\s+(-?[\d.]+) LUFS", log)[-1])
            parts.append((part, gain))
            print(f"{name} {p['piece']}: {a:.2f}s to {b:.2f}s of {p['source']}, {pan}, gain {gain:+.1f} dB", flush=True)
        chains = []
        for i, (_, gain) in enumerate(parts):
            pad = f",apad=pad_dur={GAP if pieces[i]['piece'] == 'intro' else TAPE_GAP}" if i < len(parts) - 1 else ""
            chains.append(f"[{i}:a]volume={gain:.2f}dB,alimiter=limit=0.84:level=false{pad}[p{i}]")
        graph = ";".join(chains) + ";" + "".join(f"[p{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1"
        out = WORK / "episodes" / f"{name}.mp3"
        out.parent.mkdir(parents=True, exist_ok=True)
        ff(*[x for part, *_ in parts for x in ("-i", part)], "-filter_complex", graph, "-b:a", "96k",
           "-metadata", f"title={pieces[0]['title']}", "-metadata", f"artist={pieces[0]['speaker']}",
           "-metadata", "album=1963 Pastor's Conference", out)
        print("wrote", out.relative_to(ROOT), flush=True)


if __name__ == "__main__":
    episodes = OrderedDict()
    for row in csv.DictReader(open(sys.argv[1], newline="")):
        if len(sys.argv) < 3 or row["episode"] in sys.argv[2:]:
            episodes.setdefault(row["episode"], []).append(row)
    with ProcessPoolExecutor(max_workers=6) as pool:
        list(pool.map(build, episodes, episodes.values()))
