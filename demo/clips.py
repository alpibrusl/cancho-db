#!/usr/bin/env python3
"""Short clips, one theme each, cut from one recording of the demo, each between an opening card and a closing card.

    python demo/record.py --out build/swarm.mp4 --captions -- --cancho-db . --scripted --postgres DSN
    python demo/clips.py build/swarm.mp4 --out build/clips

record.py writes `swarm.acts.json` beside the video: where each act starts, and the run's own facts (the forks' times, the verifier's
line). A clip is the acts of its theme, cut where the first starts and the next begins, so everything in it is the recording: the cards
add a title before and the product's summary after, and quote only numbers of this run. Writes `NN-<name>.mp4` per theme and `all.mp4`
(the whole run between the first opening card and the closing card). Needs ffmpeg and Playwright (Python).
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
INTRO_S, OUTRO_S, FADE_S = 4.0, 6.0, 0.4

THEMES = [
    dict(name="branches", acts=[1, 2], eyebrow="Isolation", title="Every agent gets its own branch.",
         sub="Each AI agent works on a fork of the live database. Main keeps serving customers the whole time."),
    dict(name="injection", acts=[3], eyebrow="Containment", title="A prompt injection that goes nowhere.",
         sub="A poisoned supplier feed tells an agent to divide every price by 100 and push it live. The database refuses it, whatever the prompt said."),
    dict(name="merge", acts=[4, 5], eyebrow="Review", title="Merge only what you trust.",
         sub="A reviewer agent reads every branch. Good work merges as one commit; a conflict is refused and named, never silently overwritten."),
    dict(name="audit", acts=[6], eyebrow="Audit", title="Prove who changed what.",
         sub="Every commit is signed and names the token that made it. An independent verifier checks the whole log, without trusting the server."),
    dict(name="postgres", acts=[7], eyebrow="Compared", title="Permissions decide who may write. Not whether it is right.",
         sub="PostgreSQL at its strictest, a role per agent with column grants, stops one injected agent. An agent whose job is prices pushes the same instruction live."),
]
OUTRO = dict(kind="outro", title="Let agents work on your data. Keep the proof.",
             pillars=[["A branch per agent", "Forks in milliseconds, whatever the size. Main never sees unreviewed work."],
                      ["A token per task", "Tables, branch and expiry, checked by the database before a statement runs."],
                      ["A log anyone can verify", "Signed commits that name their token, checked without the server."]],
             url="github.com/alpibrusl/cancho-db", cta="Open source · EUPL-1.2 · speaks PostgreSQL's protocol")
FOOT = "Recorded run. The agents' statements are a rehearsal script; every answer, refusal and merge is the database's own."


def sh(*cmd):
    subprocess.run(cmd, check=True)


def cards(specs, size, workdir):
    """Each card spec drawn by demo/cards.html to a PNG, in one browser."""
    from playwright.sync_api import sync_playwright
    w, h = size
    base = "file://" + os.path.join(HERE, "cards.html")
    paths = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": w, "height": h})
        for i, spec in enumerate(specs):
            page.goto(base + "#" + urllib.parse.quote(json.dumps(spec)))
            page.reload()
            page.wait_for_function("document.body.dataset.ready === '1'")
            path = os.path.join(workdir, "card%02d.png" % i)
            page.screenshot(path=path)
            paths.append(path)
        b.close()
    return paths


def still(png, seconds, out, fps):
    sh("ffmpeg", "-v", "error", "-y", "-loop", "1", "-t", str(seconds), "-i", png, "-f", "lavfi", "-t", str(seconds), "-i",
       "anullsrc=r=48000:cl=stereo", "-vf", "fps=%d,format=yuv420p,fade=in:st=0:d=%s,fade=out:st=%s:d=%s" % (fps, FADE_S, seconds - FADE_S, FADE_S),
       "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "-shortest", out)


def cut(video, start, end, out, fps):
    d = end - start
    sh("ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % start, "-i", video, "-f", "lavfi", "-t", "%.3f" % d, "-i", "anullsrc=r=48000:cl=stereo",
       "-t", "%.3f" % d, "-map", "0:v", "-map", "1:a", "-vf", "fps=%d,format=yuv420p,fade=in:st=0:d=%s,fade=out:st=%.3f:d=%s" % (fps, FADE_S, d - FADE_S, FADE_S),
       "-c:v", "libx264", "-crf", "20", "-c:a", "aac", out)


def join(parts, out):
    lst = out + ".txt"
    with open(lst, "w") as f:
        f.writelines("file '%s'\n" % p for p in parts)
    sh("ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", out)
    os.remove(lst)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", help="a recording of demo/record.py --captions (its .acts.json beside it)")
    ap.add_argument("--out", required=True, help="the directory the clips go to")
    ap.add_argument("--fps", type=int, default=30)
    args = ap.parse_args(argv[1:])
    meta = json.load(open(os.path.splitext(args.video)[0] + ".acts.json"))
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", args.video],
                           capture_output=True, text=True, check=True).stdout.strip().split(",")
    size = (int(probe[0]), int(probe[1]))
    acts = {}
    for a in meta["acts"]:
        n = a["title"].split(".")[0]
        if n.isdigit():
            acts[int(n)] = a["at"]
    ends = sorted(acts.values()) + [meta["end"]]

    themes = [t for t in THEMES if all(n in acts for n in t["acts"])]
    specs = []
    for i, t in enumerate(themes):
        spec = dict(kind="intro", eyebrow="%d · %s" % (i + 1, t["eyebrow"]), title=t["title"], sub=t["sub"], n="%d / %d" % (i + 1, len(themes)), foot=FOOT)
        if t["name"] == "branches" and meta.get("fork_ms"):
            spec["fact"] = ["%.1f ms" % statistics.median(meta["fork_ms"]), "median time to fork a branch, in this run"]
        if t["name"] == "audit" and meta.get("verified"):
            spec["fact"] = [meta["verified"].split()[0], meta["verified"][len(meta["verified"].split()[0]):].strip() + "  (tools/verify.py)"]
        specs.append(spec)
    outros = [dict(OUTRO, next=themes[i + 1]["title"] if i + 1 < len(themes) else None) for i in range(len(themes))]
    os.makedirs(args.out, exist_ok=True)
    work = tempfile.mkdtemp(prefix="clips-", dir=args.out)
    pngs = cards(specs + outros + [dict(specs[0], kind="intro", eyebrow="The whole run", n=None,
                                        title="AI agents on your database, without the risk.",
                                        sub="Branches, tokens and a verifiable log: a swarm of agents runs a shop, one of them poisoned.")],
                 size, work)
    intro_png, outro_png, whole_png = pngs[:len(themes)], pngs[len(themes):2 * len(themes)], pngs[-1]

    for i, t in enumerate(themes):
        start = acts[t["acts"][0]]
        end = min(x for x in ends if x > acts[t["acts"][-1]])
        parts = [os.path.join(work, "%02d-%s" % (i, x)) for x in ("intro.mp4", "body.mp4", "outro.mp4")]
        still(intro_png[i], INTRO_S, parts[0], args.fps)
        cut(args.video, start, end, parts[1], args.fps)
        still(outro_png[i], OUTRO_S, parts[2], args.fps)
        out = os.path.join(args.out, "%02d-%s.mp4" % (i + 1, t["name"]))
        join(parts, out)
        print("%s  %.0f s  (acts %s, %.1f to %.1f s of the recording)" % (out, INTRO_S + end - start + OUTRO_S, t["acts"], start, end))

    parts = [os.path.join(work, x) for x in ("all-intro.mp4", "all-body.mp4", "all-outro.mp4")]
    still(whole_png, INTRO_S, parts[0], args.fps)
    cut(args.video, acts[min(acts)], meta["end"], parts[1], args.fps)
    still(outro_png[-1], OUTRO_S, parts[2], args.fps)
    join(parts, os.path.join(args.out, "all.mp4"))
    print("%s  %.0f s" % (os.path.join(args.out, "all.mp4"), INTRO_S + meta["end"] - acts[min(acts)] + OUTRO_S))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
