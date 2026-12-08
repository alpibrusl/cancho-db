#!/usr/bin/env python3
"""Record the demo's dashboard to a video with Playwright while swarm.py runs, with an optional voice-over.

    python demo/record.py --out build/swarm.webm -- --cancho-db . --scripted
    python demo/record.py --out build/swarm.mp4 --voice-cmd "../cancho-gpu/scripts/media speak" \\
        --check-cmd "../cancho-gpu/scripts/media transcribe" -- --cancho-db . --fooled-catalog --api-key-file KEY

Everything after `--` is passed to swarm.py, which is started with `--hold` and a short start delay so that the page is open before the
first act. With `--voice-cmd` (demo/narration.py): the act lines are made first and the runner holds each act on screen as long as its
line; after the run, the event lines whose events happened are made, and every line is mixed under the video at the time its act or event
appeared. `--check-cmd` hears each line with a speech recogniser and makes it again (another seed) until the words match.
Needs `pip install playwright`, `playwright install chromium`, and ffmpeg for a voice-over.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import narration  # noqa: E402


def main(argv):
    cut = argv.index("--") if "--" in argv else len(argv)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="the video file (.webm, or .mp4 with a voice-over)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--size", default="1440x900")
    ap.add_argument("--tail", type=float, default=4.0, help="seconds to keep recording after the end")
    ap.add_argument("--voice-cmd", help="a text-to-speech command, called as `<cmd> TEXT -o DIR [--seed N] [voice args]`, writing DIR/speech.wav")
    ap.add_argument("--voice-args", default="--voice ryan --language english", help="passed to the voice command after the text")
    ap.add_argument("--check-cmd", help="a speech-to-text command, `<cmd> WAV -o DIR`, writing DIR/transcript.txt: each line is heard before use")
    ap.add_argument("--voice-cache", default=None, help="where made lines are kept (default build/voice beside --out)")
    ap.add_argument("--captions", action="store_true", help="the narration as captions on the page (and an .srt beside the video), no voice")
    ap.add_argument("--remix", metavar="WORKDIR", help="voice an earlier recording again (its record-* directory), without running anything")
    args = ap.parse_args(argv[1:cut])
    if args.remix:
        narration.CHECK["cmd"] = args.check_cmd
        meta = json.load(open(os.path.join(args.remix, "video.json")))
        events = [json.loads(line) for line in open(os.path.join(args.remix, "run", "events.jsonl"))]
        start = [e for e in events if e["kind"] == "start"][0]
        cache = args.voice_cache or os.path.join(os.path.dirname(os.path.abspath(args.out)), "voice")
        plan = narration.schedule(events, start["epoch"] - meta["t0"], args.voice_cmd, cache, args.voice_args.split())
        print("remixed %s, %.0f s, %d spoken lines" % (args.out, narration.mix(meta["video"], plan, os.path.abspath(args.out)), len(plan)))
        return 0
    swarm_args = argv[cut + 1:]

    from playwright.sync_api import sync_playwright

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="record-", dir=os.path.dirname(out))
    extra = ["--workdir", os.path.join(workdir, "run")]
    voice_args = args.voice_args.split()
    cache = args.voice_cache or os.path.join(os.path.dirname(out), "voice")
    if args.captions:
        extra += ["--captions"]
    elif args.voice_cmd:
        narration.CHECK["cmd"] = args.check_cmd
        print("making the act lines ...", flush=True)
        holds = narration.act_holds(args.voice_cmd, cache, voice_args)
        with open(os.path.join(workdir, "holds.json"), "w") as f:
            json.dump(holds, f)
        extra += ["--act-holds", os.path.join(workdir, "holds.json")]

    w, h = (int(x) for x in args.size.split("x"))
    runner = subprocess.Popen([sys.executable, os.path.join(HERE, "swarm.py"), "--hold", "--start-delay", "4", "--dash-port", str(args.port)]
                              + extra + swarm_args)
    try:
        url = "http://127.0.0.1:%d/" % args.port
        for _ in range(150):
            try:
                urllib.request.urlopen(url, timeout=1).read()
                break
            except OSError:
                time.sleep(0.2)
        viddir = os.path.join(workdir, "video")
        os.makedirs(viddir, exist_ok=True)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": w, "height": h}, record_video_dir=viddir, record_video_size={"width": w, "height": h},
                                      color_scheme="dark")
            page = ctx.new_page()
            video_t0 = time.time()
            page.goto(url)
            # `fin` comes when the last line of the narration has been shown or said, after the run's own end
            page.wait_for_function("document.body.dataset.fin !== undefined", timeout=40 * 60 * 1000)
            time.sleep(args.tail)
            ok = page.evaluate("document.body.dataset.end")
            video = page.video.path()
            ctx.close()
            browser.close()
    finally:
        runner.terminate()
        runner.wait()

    if args.captions:
        events = [json.loads(line) for line in open(os.path.join(workdir, "run", "events.jsonl"))]
        start = [e for e in events if e["kind"] == "start"][0]
        caps = [e for e in events if e["kind"] == "caption"]
        if out.endswith(".mp4"):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-movflags",
                            "+faststart", out], check=True)
        else:
            shutil.move(video, out)
        narration.srt(caps, start["epoch"] - video_t0, os.path.splitext(out)[0] + ".srt")
        # where each act starts in the video, and the run's own facts the cards may quote (demo/clips.py)
        offset = start["epoch"] - video_t0
        forks = [float(e["text"].split(" in ")[1].split()[0]) for e in events if e["kind"] == "say" and e.get("agent") == "owner"
                 and e.get("text", "").startswith("forked ")]
        verified = [e.get("line") for e in events if e["kind"] == "commits"]
        with open(os.path.splitext(out)[0] + ".acts.json", "w") as f:
            json.dump({"acts": [{"title": e["title"], "at": round(offset + e["t"], 3)} for e in events if e["kind"] == "act"],
                       "end": round(offset + events[-1]["t"], 3), "fork_ms": forks, "verified": verified[-1] if verified else None}, f, indent=1)
        print("recorded %s with %d captions, and %s (the run ended %s)" % (out, len(caps), os.path.splitext(out)[0] + ".srt", ok))
        return 0 if ok == "ok" else 1
    if not args.voice_cmd:
        shutil.move(video, out)
        print("recorded %s (the run ended %s)" % (out, ok))
        return 0 if ok == "ok" else 1

    with open(os.path.join(workdir, "video.json"), "w") as f:
        json.dump({"video": str(video), "t0": video_t0}, f)
    events = [json.loads(line) for line in open(os.path.join(workdir, "run", "events.jsonl"))]
    start = [e for e in events if e["kind"] == "start"][0]
    offset = start["epoch"] - video_t0
    print("making the event lines and mixing ...", flush=True)
    plan = narration.schedule(events, offset, args.voice_cmd, cache, voice_args)
    length = narration.mix(video, plan, out)
    print("recorded %s, %.0f s, %d spoken lines (the run ended %s)" % (out, length, len(plan), ok))
    for s, _, t in plan:
        print("  %6.1f  %s" % (s, t))
    return 0 if ok == "ok" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
