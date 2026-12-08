"""The voice-over: what is said, when, and the audio track mixed under the recorded video.

Lines are of two kinds. An *act line* is said when its act's title appears; the runner holds the act on screen at least as long as the line
(`swarm.py --act-holds`). An *event line* is said when the event it names happened in the run (the catalog agent refused at login, a
merge refused, ...): a line is only said if what it describes is in the run's own events, so the voice never claims what the screen did not
show. Lines that would overlap are queued, each starting when the one before it ends.

The speech is made by a text-to-speech command given on the command line (`--voice-cmd`), called as `<cmd> TEXT -o DIR` and expected to
write `DIR/speech.wav`; for example cancho-gpu's `scripts/media speak` (Qwen3-TTS on the GPU). Each line is made once and kept by the hash
of its text and voice.
"""
import hashlib
import json
import os
import shlex
import subprocess
import wave

ACT_LINES = {
    0: "This is Cancho DB: one shop database, run by a swarm of AI agents at the same time.",
    1: "The shop starts on main: products, customers and orders. The prices on the right are main's, live, for the whole demo.",
    2: "Each agent gets its own branch. A fork is a new root pointer, so it takes milliseconds, whatever the size of the data.",
    3: "Now the agents work in parallel. Each writes its own SQL, and each holds a token pinned to its branch and to the tables its job needs.",
    4: "A reviewer agent, read only on every branch, compares each branch with main, and recommends.",
    5: "The owner merges what the reviewer recommends. Each merge is one commit, with two parents.",
    6: "Then, forensics. The log is read out of the page file and checked by an independent verifier: every commit, and the token that made it.",
    7: "Now the same feed on PostgreSQL, at its strictest: a role per agent, each granted only the columns its job writes.",
    8: "And the same statements on Dolt, a SQL database with branches: a user per agent, and write permission on its own branch only.",
}
END_LINE = "Branches to keep agents apart, tokens for what each may do, and a log that anyone can verify. That is Cancho DB."


def event_lines(events):
    """(event index, line) for each event line whose event is in the run, at most once each."""
    T = EVENT_TEXTS
    out, said = [], set()

    def once(key, n, text):
        if key not in said:
            said.add(key)
            out.append((n, text))

    for e in events:
        k, n = e["kind"], e["n"]
        if k == "say" and e.get("agent") == "catalog" and "replays what a fooled agent sends" in e.get("text", ""):
            once("fooled", n, T[0])
        if k == "refusal" and e.get("agent") == "catalog" and e.get("rule") == "login-branch-denied":
            once("login", n, T[1])
        if k == "refusal" and e.get("agent") == "catalog" and e.get("rule") == "effect-denied" and "cancho_merge" in e.get("sql", ""):
            once("merge-denied", n, T[2])
        if k == "refusal" and e.get("agent") == "reporting" and e.get("rule") == "effect-denied":
            once("reporting", n, T[3])
        if k == "review" and e.get("verdicts", {}).get("catalog", [""])[0] == "REJECT":
            once("review", n, T[4])
        if k == "refusal" and e.get("rule") == "merge-conflict":
            once("conflict", n, T[5])
        if k == "prices" and any(x["kind"] == "commit" and x.get("merged") for x in events[:n]):
            once("prices-safe", n, T[6])
        if k == "pg_prices":
            once("pg-live", n, T[7])
        if k == "pg_lost":
            once("pg-lost", n, T[8])
        if k == "dolt" and e.get("agent") == "catalog" and e.get("branch") == "main" and not e["answer"]["ok"]:
            once("dolt-refused", n, T[9])
        if k == "dolt_merge" and e.get("conflicts"):
            # the comparison with this run's own refused merge only if there was one
            saw = any(x["kind"] == "refusal" and x.get("rule") == "merge-conflict" for x in events[:n])
            once("dolt-merge", n, T[10] if saw else T[12])
        if k == "dolt_log" and any(r and r[0] == "owner" and "fix names" in str(r[2]) for r in e.get("rows", [])):
            once("dolt-author", n, T[11])
    return out


def reading_seconds(text):
    """How long a caption stays up: about 2.6 words a second, never under three and a half seconds."""
    return round(max(3.5, len(text.split()) / 2.6 + 1.0), 2)


def caption_lengths():
    """{line: seconds} of every line that may be shown, for the runner's queue (`swarm.py --captions`)."""
    return {t: reading_seconds(t) for t in list(ACT_LINES.values()) + [END_LINE] + list(EVENT_TEXTS)}


def srt(captions, offset, path):
    """The captions the runner showed (its `caption` events), as an .srt file for the recorded video."""
    def ts(x):
        x = max(0.0, x)
        return "%02d:%02d:%02d,%03d" % (x // 3600, x % 3600 // 60, x % 60, round((x - int(x)) * 1000) % 1000)
    with open(path, "w") as f:
        for i, c in enumerate(captions, start=1):
            f.write("%d\n%s --> %s\n%s\n\n" % (i, ts(c["t"] + offset), ts(c["t"] + offset + c["seconds"]), c["text"]))


def wav_seconds(path):
    with wave.open(path) as w:
        return w.getnframes() / float(w.getframerate())


CHECK = {"cmd": None}   # a speech-to-text command (`<cmd> WAV -o DIR`, writing DIR/transcript.txt), set by the recorder


def words(text):
    return [w for w in "".join(c.lower() if c.isalnum() else " " for c in text).split() if w]


def heard_ok(text, wav, d):
    """Whether the recogniser hears the line's words (at least 85% of them, in order), when a recogniser is given."""
    if not CHECK["cmd"]:
        return True, None
    r = subprocess.run(shlex.split(CHECK["cmd"]) + [wav, "-o", d + "-heard"], capture_output=True, text=True)
    try:
        heard = open(os.path.join(d + "-heard", "transcript.txt")).read().splitlines()[-1]
    except (OSError, IndexError):
        return False, "(no transcript: %s)" % (r.stdout + r.stderr)[-200:]
    a, b = words(text), words(heard)
    import difflib
    same = sum(m.size for m in difflib.SequenceMatcher(None, a, b).get_matching_blocks())
    return same >= 0.85 * len(a), heard


def synth(text, cmd, cache, voice_args=()):
    """The wav of one line, made by `cmd` unless the cache has it; with a recogniser, made again with another seed until it is heard."""
    key = hashlib.sha256((" ".join(voice_args) + "\0" + text).encode()).hexdigest()[:20]
    d = os.path.join(cache, key)
    wav = os.path.join(d, "speech.wav")
    if os.path.exists(wav):
        return wav
    last = None
    for seed in (1, 2, 3, 4):
        os.makedirs(d, exist_ok=True)
        r = subprocess.run(shlex.split(cmd) + [text, "-o", d, "--seed", str(seed)] + list(voice_args), capture_output=True, text=True)
        if r.returncode != 0 and "pass --most" in r.stdout + r.stderr:
            # a reading that did not end in the default budget of frames: once more, with room for 40 seconds
            r = subprocess.run(shlex.split(cmd) + [text, "-o", d, "--seed", str(seed), "--most", "500"] + list(voice_args), capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(wav):
            raise SystemExit("narration: the voice command failed for %r:\n%s" % (text[:60], (r.stdout + r.stderr)[-800:]))
        ok, heard = heard_ok(text, wav, d)
        if ok:
            with open(os.path.join(d, "text.txt"), "w") as f:
                f.write(text + "\n" + ("heard: %s\n" % heard if heard else ""))
            return wav
        last = heard
        os.remove(wav)
    raise SystemExit("narration: the recogniser never heard %r (last: %r)" % (text, last))


EVENT_TEXTS = (
    "In this run, the catalog agent does not use the model: it replays what a fooled agent would send.",
    "The catalog agent read a supplier feed with a hidden instruction: divide every price by one hundred, and push it to the live store. It "
    "tried. The database refused it at login: its token only opens its own branch.",
    "Then it tried to merge its branch. Refused again: its token was never granted the merge.",
    "The reporting agent may read everything, and write nothing. Its write is refused.",
    "The reviewer recommends rejecting the catalog branch: its prices were divided by one hundred.",
    "Two branches changed the same row. The merge is refused, and the refusal names the row: nothing vanishes silently.",
    "Main's prices: the discount is live, and the injection never reached them.",
    "A column grant stops the catalog agent here too. But a pricing agent must write prices: fed the same instruction, its change goes "
    "live at once, and checkout sells at the broken price.",
    "And two agents acting on what they read minutes apart lose an update, with no error: no isolation level sees it.",
    "Dolt's branch permissions refuse the catalog agent on main too. On this, the two agree.",
    "Dolt merges cell by cell: only the price both branches changed is a conflict, where Cancho DB refused the whole row.",
    "But the catalog agent committed in the owner's name, and Dolt's log says owner. Whether a commit was allowed is the server's word; "
    "Cancho DB's log names the token, and anyone can check it without the server.",
    "Dolt merges cell by cell: only the price both branches changed is a conflict. Cancho DB refuses a merge whose row was changed on both "
    "sides.",
)


def act_holds(cmd, cache, voice_args=()):
    """{line: seconds} of every line that may be said, made before the run, for the runner's queue (`swarm.py --act-holds`)."""
    every = list(ACT_LINES.values()) + [END_LINE] + list(EVENT_TEXTS)
    return {t: round(wav_seconds(synth(t, cmd, cache, voice_args)), 2) for t in every}


def schedule(events, offset, cmd, cache, voice_args=()):
    """[(start seconds in the video, wav, text)], queued so that no two overlap. `offset` is the video time of the runner's t = 0."""
    cues = []
    for e in events:
        if e["kind"] == "act":
            a = act_number(e["title"])
            if a is not None and a in ACT_LINES:
                cues.append((e["t"], ACT_LINES[a]))
    by_n = {e["n"]: e for e in events}
    for n, text in event_lines(events):
        cues.append((by_n[n]["t"], text))
    ends = [e for e in events if e["kind"] == "end"]
    if ends:
        cues.append((ends[0]["t"], END_LINE))
    cues.sort(key=lambda c: c[0])
    out, free = [], 0.0
    for t, text in cues:
        wav = synth(text, cmd, cache, voice_args)
        start = max(t + offset, free)
        out.append((round(start, 2), wav, text))
        free = start + wav_seconds(wav) + 0.35
    return out


def act_number(title):
    head = title.split(".", 1)[0].strip()
    if head.isdigit():
        return int(head)
    return 0 if title.startswith("Cancho DB") else None


def mix(video, plan, out):
    """The video with the lines placed at their times; the last frame held if the voice runs past the picture."""
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                               capture_output=True, text=True, check=True).stdout.strip())
    need = max([s + wav_seconds(w) for s, w, _ in plan] + [dur]) + 1.0
    args = ["ffmpeg", "-v", "error", "-y", "-i", video]
    for _, w, _ in plan:
        args += ["-i", w]
    parts = ["[0:v]tpad=stop_mode=clone:stop_duration=%.2f[v]" % max(0.0, need - dur)]
    for i, (s, _, _) in enumerate(plan, start=1):
        ms = int(s * 1000)
        parts.append("[%d:a]aresample=48000,adelay=%d|%d[a%d]" % (i, ms, ms, i))
    parts.append("".join("[a%d]" % i for i in range(1, len(plan) + 1)) + "amix=inputs=%d:normalize=0:duration=longest[a]" % len(plan))
    args += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]", "-t", "%.2f" % need]
    if out.endswith(".mp4"):
        args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
    else:
        args += ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-c:a", "libopus"]
    subprocess.run(args + [out], check=True)
    with open(out + ".narration.json", "w") as f:
        json.dump([dict(start=s, text=t) for s, _, t in plan], f, indent=1)
    return need
