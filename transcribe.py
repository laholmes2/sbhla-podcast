"""Download session recordings and make timestamped transcripts, all on this Mac.

Usage: python3 transcribe.py data/sermons.csv

Writes work/<year-number>/source.mp3, a.wav, transcript.json and transcript.txt.
Anything already finished is skipped, so it is safe to run again.
"""
import csv, json, re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WORK = Path(__file__).parent / "work"
MODEL = Path.home() / "Desktop/History Database Project/baptist2baptist-archive/whisper-models/ggml-small.en.bin"
CHUNK, OVERLAP = 1245, 10


def fetch(url):
    d = WORK / re.search(r"sbc_pc_(\d{4}-\d+)", url)[1]
    d.mkdir(parents=True, exist_ok=True)
    if not (d / "source.mp3").exists():
        subprocess.run(["curl", "-sf", "--retry", "3", "-o", d / "part.mp3", url], check=True)
        (d / "part.mp3").rename(d / "source.mp3")
    if not (d / "a.wav").exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", d / "source.mp3", "-ac", "1", "-ar", "16000", d / "tmp.wav"], check=True)
        (d / "tmp.wav").rename(d / "a.wav")
    return d


def chunk(job):
    d, i = job
    out = d / f"c{i}"
    if not (d / "transcript.json").exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(i * CHUNK), "-t", str(CHUNK + OVERLAP), "-i", d / "a.wav", f"{out}.wav"], check=True)
        subprocess.run(["whisper-cli", "-m", MODEL, "-f", f"{out}.wav", "-t", "3", "-mc", "0", "-oj", "-of", out, "-np"], check=True, capture_output=True)
        Path(f"{out}.wav").unlink()


def merge(d, n):
    if (d / "transcript.json").exists():
        return
    segs = []
    for i in range(n):
        lo = i * CHUNK
        for s in json.loads((d / f"c{i}.json").read_text(errors="replace"))["transcription"]:
            a, b = (s["offsets"][k] / 1000 + lo for k in ("from", "to"))
            if (i and a < lo + 5) or (i < n - 1 and a >= lo + CHUNK + 5):
                continue
            segs.append((a, b, s["text"].strip()))
    (d / "transcript.txt").write_text("\n".join(f"{int(a)//60:02d}:{a%60:04.1f} {t}" for a, b, t in segs))
    (d / "transcript.json").write_text(json.dumps(segs))
    print("done", d.name, flush=True)


urls = [r["mp3_url"] for r in csv.DictReader(open(sys.argv[1], newline=""))]
with ThreadPoolExecutor(3) as pool:
    dirs = list(pool.map(fetch, urls))
    print("downloads done", flush=True)
    counts = {d: -(-((d / "a.wav").stat().st_size // 32000) // CHUNK) for d in dirs}
    futures = {d: [pool.submit(chunk, (d, i)) for i in range(counts[d])] for d in dirs}
    for d, fs in futures.items():
        for f in fs:
            f.result()
        merge(d, counts[d])
