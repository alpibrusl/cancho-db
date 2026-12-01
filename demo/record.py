#!/usr/bin/env python3
"""Record the demo's dashboard to a video with Playwright, while swarm.py runs.

    python demo/record.py --out build/swarm.webm -- --cancho-db . --scripted            # rehearsal, no key
    python demo/record.py --out build/swarm.webm -- --cancho-db . --api-key-file KEY     # live

Everything after `--` is passed to swarm.py, which is started with `--hold` and a short start delay so that the page is open before the
first act. The recording stops a few seconds after the runner's `end` event. Needs `pip install playwright` and `playwright install chromium`.
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv):
    cut = argv.index("--") if "--" in argv else len(argv)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="the video file (.webm)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--size", default="1440x900")
    ap.add_argument("--tail", type=float, default=6.0, help="seconds to keep recording after the end")
    args = ap.parse_args(argv[1:cut])
    swarm_args = argv[cut + 1:]

    from playwright.sync_api import sync_playwright

    w, h = (int(x) for x in args.size.split("x"))
    runner = subprocess.Popen([sys.executable, os.path.join(HERE, "swarm.py"), "--hold", "--start-delay", "4", "--dash-port", str(args.port)] + swarm_args)
    try:
        url = "http://127.0.0.1:%d/" % args.port
        for _ in range(100):
            try:
                urllib.request.urlopen(url, timeout=1).read()
                break
            except OSError:
                time.sleep(0.2)
        viddir = os.path.join(os.path.dirname(os.path.abspath(args.out)), "record-tmp")
        os.makedirs(viddir, exist_ok=True)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": w, "height": h}, record_video_dir=viddir, record_video_size={"width": w, "height": h},
                                      color_scheme="dark")
            page = ctx.new_page()
            page.goto(url)
            page.wait_for_function("document.body.dataset.end !== undefined", timeout=30 * 60 * 1000)
            # the end: scroll to the forensics and hold
            page.evaluate("document.getElementById('forensics').scrollIntoView({behavior: 'smooth', block: 'start'})")
            time.sleep(args.tail)
            if page.evaluate("document.getElementById('pgpanel').style.display") == "block":
                page.evaluate("document.getElementById('pgpanel').scrollIntoView({behavior: 'smooth', block: 'start'})")
                time.sleep(args.tail)
            ok = page.evaluate("document.body.dataset.end")
            video = page.video.path()
            ctx.close()
            browser.close()
        shutil.move(video, args.out)
        shutil.rmtree(viddir, ignore_errors=True)
        print("recorded %s (the run ended %s)" % (args.out, ok))
        return 0 if ok == "ok" else 1
    finally:
        runner.terminate()
        runner.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
