#!/usr/bin/python3
"""
Signal's two-week log: a plain record of what Claude Code did, kept on your own Mac.

Claude Code can run a small script of yours when a session starts and after each reply.
This is that script. It writes one line of facts and drops everything else. It never runs
before an action, never uses the network and always ends cleanly, so it can't hold Claude up.

    python3 signal_log.py on       read one page and say yes, and it runs for 14 days
    python3 signal_log.py show     what the log holds, in plain words
    python3 signal_log.py mark     the last daily line told you something new
    python3 signal_log.py pause    stop for now, and leave the gap in the log
    python3 signal_log.py resume   carry on
    python3 signal_log.py off      take it off, and see how the trial went

It needs only the Python that comes with Apple's developer tools (3.9 or later).
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path

HOME = Path.home() / ".signal"
LOG, STATE, PROBLEMS = HOME / "log.jsonl", HOME / "state.json", HOME / "problems.txt"
UNSAID = HOME / "unsaid"  # an empty file for each session that hasn't shown its note yet
CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")

# What Claude Code tells the script about, and the word the log uses for it.
EVENTS = {
    "SessionStart": "start",
    "Stop": "reply",
    "SubagentStop": "helper reply",
    "StopFailure": "failed reply",
    "Interrupt": "interrupted reply",
}
# "|| true" matters. Python ends with 2 when a script is missing, and after a reply Claude Code
# reads 2 as "keep going". This way a deleted script does nothing at all.
# "-I" keeps a project's own Python files out of it.
COMMAND = '/usr/bin/python3 -I "$HOME/.signal/signal_log.py" hook 2>/dev/null || true'
OURS = "/.signal/signal_log.py"  # how the script finds its own entries again
NEEDS = (2, 1, 335)  # the first Claude Code that reports an interrupted reply
MAIN_REPLIES = ("reply", "failed reply", "interrupted reply")
DAYS = 14
MARKS_TO_KEEP = 2
MOMENT = timedelta(minutes=1)  # how far the log and Claude Code's own notes may drift apart

PAGE = """
SIGNAL: A LOG OF YOUR AI USE ON THIS MAC, FOR {days} DAYS

What it keeps
  One line when a Claude Code session starts and one after each reply: the time, the
  folder's name, the model, the session's number, and whether the reply finished, failed
  or was interrupted. Once a day it counts how many actions ran and how many were blocked
  before they could, from the notes Claude Code already keeps here.

What it never keeps
  Your words, Claude's words, file names, commands or results. Claude Code hands some of
  them to the script for a moment, and the script drops them.

Where it goes
  {log}, which only your account can open. It uses no network.{copy}

What it can't see
  Chat in a browser, coding sessions that run in the cloud, and other AI tools.

What changes on this Mac
  {settings} gets {events} small entries, one for each kind of event.
  A copy of that file as it is now goes into {home}.

You stay in charge
  Every new session tells you the log is on: at the start in Terminal, and with the first
  reply in the app, which shows nothing earlier.
  Pause it, resume it or take it off with the same script. It stops logging by itself on {ends}.
  Those commands work only in Terminal, so Claude can't switch off its own log by accident.
"""
COPY = """
  Each day's line of numbers also goes into this file, in place of the line before. The
  file may be shared or synced: {copy}"""


# Small helpers


def now():
    return datetime.now().astimezone()


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def midnight(day):
    return datetime.combine(day, time.min).astimezone()


def clean(text, limit=80):
    """Printable characters only, so a folder's name can't smuggle anything into your terminal."""
    return "".join(c for c in str(text or "") if c.isprintable())[:limit].strip()


def nice_day(day):
    return f"{day:%a} {day.day} {day:%b}"


def swap(path, text, access=0o600):
    """Replace a file in one step, so a crash can't leave half of it."""
    handle, draft = tempfile.mkstemp(dir=path.parent, prefix=".signal-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(draft, access)
        os.replace(draft, path)
    except BaseException:
        os.unlink(draft)
        raise


def load():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def update(**changes):
    """Change the settings of the log, one process at a time."""
    with open(HOME / "state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = {**load(), **changes}
        swap(STATE, json.dumps(state, indent=2, ensure_ascii=False))
    return state


def status(state, at):
    """off, on, paused or ended."""
    if not state.get("ends"):
        return "off"
    if at >= when(state["ends"]):
        return "ended"
    return "paused" if state.get("paused") else "on"


def write(**facts):
    """Add one line. One short write at the end of the file, so sessions can't mix their lines."""
    line = json.dumps({"at": now().isoformat(timespec="seconds"), **facts}, ensure_ascii=False)
    handle = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(handle, (line + "\n").encode("utf-8"))
    finally:
        os.close(handle)


def lines():
    found = []
    try:
        with open(LOG, encoding="utf-8") as f:
            for text in f:
                try:
                    found.append(json.loads(text))
                except ValueError:
                    continue
    except OSError:
        pass
    return found


def problem(where, error):
    """Note that something went wrong, and never what was being read at the time."""
    try:
        with open(PROBLEMS, "a", encoding="utf-8") as f:
            f.write(f"{now().isoformat(timespec='seconds')} {where} {type(error).__name__}\n")
    except OSError:
        pass


# After each reply


def folder(raw):
    path = os.environ.get("CLAUDE_PROJECT_DIR") or raw.get("cwd") or ""
    path = path.split("/.claude/worktrees/")[0]
    return clean(os.path.basename(path.rstrip("/"))) or None


def note(state, at):
    """The short note each session shows. Fixed words, dates and numbers only."""
    current = status(state, at)
    if current == "on":
        text = (
            f"Signal is logging until {nice_day(when(state['ends']))}. It keeps the time, folder "
            "and model of each reply, and none of the words."
        )
    elif current == "paused":
        text = (
            "Signal is paused, so nothing is being logged. "
            "To carry on, run: python3 ~/.signal/signal_log.py resume"
        )
    else:
        result = "The last days are being counted." if due(state, at) else verdict(lines())
        text = (
            f"Signal's trial is over, so nothing is being logged. {result} "
            "To take it off, run: python3 ~/.signal/signal_log.py off"
        )
    if state.get("line"):
        text += "\n" + state["line"]
    out = {"systemMessage": text}
    if current == "on" and state.get("line"):
        out["hookSpecificOutput"] = {
            "hookEventName": "SessionStart",
            "additionalContext": "The user keeps a log called Signal. Only if they say its last "
            "daily line told them something new, run: "
            "/usr/bin/python3 ~/.signal/signal_log.py mark",
        }
    return out


def seen(state):
    """Remember which daily line you were shown, so a mark goes to that one."""
    if state.get("line") and state.get("shown") != state["counted"]:
        update(shown=state["counted"])


def say_later(session, at):
    """Leave an empty file as a reminder to show the note at this session's first reply."""
    UNSAID.mkdir(exist_ok=True)
    for old in UNSAID.iterdir():
        try:
            if old.stat().st_mtime < (at - timedelta(days=2)).timestamp():
                old.unlink()  # that session never got a reply
        except OSError:
            continue
    (UNSAID / session).touch()
    os.utime(UNSAID / session, (at.timestamp(), at.timestamp()))


def unsaid(session):
    """True once for each session: at its first reply since it opened in an app."""
    try:
        (UNSAID / session).unlink()
        return True
    except OSError:
        return False


def hook():
    raw = json.load(sys.stdin)
    event, state, at = raw.get("hook_event_name"), load(), now()
    session = re.sub(r"[^\w-]", "", str(raw.get("session_id") or ""), flags=re.ASCII)[:80]
    current = status(state, at)
    if event not in EVENTS or current == "off":
        return
    if event == "SessionStart":
        if raw.get("source") == "compact":  # the same session, only tidied up
            return
        print(json.dumps(note(state, at)), flush=True)
        # Only the terminal shows a note this early. An app shows one after a reply.
        if os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli":
            seen(state)
        elif session:
            say_later(session, at)
        if due(state, at):  # counted on its own, so no session waits for it
            subprocess.Popen(
                [sys.executable, "-I", os.path.abspath(__file__), "count"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    elif event == "SubagentStop" and not raw.get("agent_type"):
        return  # one of Claude Code's own small helpers, such as the one that suggests a prompt
    elif event == "Stop" and unsaid(session):
        print(json.dumps({"systemMessage": note(state, at)["systemMessage"]}), flush=True)
        seen(state)
    if current == "on":
        write(
            what=EVENTS[event],
            tool="Claude Code",
            folder=folder(raw),
            model=clean(raw.get("model")) or None,
            session=session,
        )


# Once a day


def due(state, at, whole=False):
    """The days that still need counting. Today waits until it's over, or until the log is."""
    if not state.get("counted"):
        return []
    ended = whole or status(state, at) == "ended"
    last = min(at, when(state["ends"])).date() if ended else at.date() - timedelta(days=1)
    day, days = date.fromisoformat(state["counted"]) + timedelta(days=1), []
    while day <= last:
        days.append(day)
        day += timedelta(days=1)
    return days


def stretches(log):
    """When the log was on and when it was paused, worked out from the log itself."""
    on, paused, start, gap, until = [], [], None, None, None
    for x in log:
        at = when(x["at"])
        if x["what"] == "on":
            start, gap, until = at, None, when(x["until"])
        elif x["what"] == "pause" and start:
            on.append((start, at))
            start, gap = None, at
        elif x["what"] == "resume" and gap:
            paused.append((gap, at))
            start, gap = at, None
        elif x["what"] == "off" and until:
            on += [(start, min(at, until))] if start else []
            paused += [(gap, min(at, until))] if gap else []
            start = gap = until = None
    if until:
        on += [(start, min(now(), until))] if start else []
        paused += [(gap, min(now(), until))] if gap else []
    return on, paused


def within(start, end, pairs):
    return [(max(a, start), min(b, end)) for a, b in pairs if max(a, start) < min(b, end)]


def minutes(pairs):
    return round(sum((b - a).total_seconds() for a, b in pairs) / 60)


def read(path, counts):
    """
    Facts from one of Claude Code's own session files: actions, decisions and finished replies.
    That format can change without notice, so whatever isn't there is "not known", never zero.
    """
    actions, blocked, finished = set(), {}, []
    with open(path, "rb") as f:
        for text in f:
            if not (
                b'"tool_use"' in text or b'"end_turn"' in text or b"permissionDecision" in text
            ):
                continue
            try:
                entry = json.loads(text)
                message = entry.get("message") or {}
                blocks = [b for b in message.get("content") or [] if isinstance(b, dict)]
                if entry.get("type") == "assistant":
                    at = when(entry["timestamp"])
                    if not counts(at):
                        continue
                    actions |= {b["id"] for b in blocks if b.get("type") == "tool_use"}
                    if message.get("stop_reason") == "end_turn":
                        finished.append(at)
                elif isinstance(entry.get("permissionDecision"), dict):
                    decision = entry["permissionDecision"].get("decision")
                    if decision in ("accept", "reject"):  # any other word is "not known"
                        no = decision == "reject"
                        ids = [b["tool_use_id"] for b in blocks if b.get("tool_use_id")]
                        blocked.update(dict.fromkeys(ids, no))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return actions, blocked, finished


def tally(actions, blocked, unread):
    known = [blocked[a] for a in actions if a in blocked]
    if (actions or unread) and not known:
        return {"ran": None, "blocked": None, "not_known": len(actions) or None}
    return {
        "ran": known.count(False),
        "blocked": known.count(True),
        "not_known": len(actions) - len(known),
    }


def measure(day, start, end, log):
    """One day: which sessions the log caught, and what Claude Code's own notes say was done."""
    on, paused = (within(start, end, pairs) for pairs in stretches(log))

    def counts(at):
        return any(a <= at < b for a, b in on)

    projects, sessions, own, helpers, blocked = CLAUDE / "projects", {}, set(), set(), {}
    found, unread = {True: set(), False: set()}, {True: set(), False: set()}
    # Sessions first: a helper can start with a copy of its session, and an action counts once.
    for pattern, mine in (("*/*.jsonl", True), ("*/*/subagents/**/agent-*.jsonl", False)):
        for path in projects.glob(pattern):
            name = path.stem if mine else path.relative_to(projects).parts[1]
            try:
                if path.stat().st_mtime < start.timestamp():
                    found[mine].add(name)  # it says nothing about this day
                    continue
                actions, decisions, finished = read(path, counts)
            except OSError as error:
                problem("count", error)
                unread[mine].add(name)
                continue
            found[mine].add(name)
            blocked.update(decisions)
            if mine:
                own |= actions
                if finished:
                    sessions[path.stem] = finished
            else:
                helpers |= actions - own

    # A finished reply should have its line within moments. The log keeps whole seconds.
    early, late = timedelta(seconds=2), end + timedelta(minutes=10)
    replies = [
        (x.get("session"), when(x["at"]), x["what"]) for x in log if x["what"] in MAIN_REPLIES
    ]
    logged = {
        s
        for s, finished in sessions.items()
        if any(r == s and min(finished) - early <= at < late for r, at, _ in replies)
    }
    # A forked session starts with a copy of another one, so what it copied isn't a miss.
    copied = {at for s in logged for at in sessions[s]}
    # Claude Code needs a moment to notice its new settings, so the first minute isn't one either.
    fresh = [(when(x["at"]), when(x["at"]) + MOMENT) for x in log if x["what"] == "on"]
    missed = {
        s
        for s, finished in sessions.items()
        if s not in logged
        and not set(finished) <= copied
        and not all(any(a <= at < b for a, b in fresh) for at in finished)
    }
    today = [(s, at, what) for s, at, what in replies if start <= at < end]
    said = {s for s, at, what in today if what == "reply" and at >= start + MOMENT}
    # No finished reply in any file, though there was work: then the files can't show a miss.
    unsure = not sessions and bool(said or (own and not today))
    logged |= said - missed  # its line is in the log, whatever its file says
    # A line in the log and no file to read: then what was done there isn't known.
    for x in log:
        if start <= when(x["at"]) < end and x["what"] in (*MAIN_REPLIES, "helper reply"):
            mine = x["what"] in MAIN_REPLIES
            if x.get("session") not in found[mine]:
                unread[mine].add(x.get("session"))
    try:
        faults = PROBLEMS.read_text(encoding="utf-8").count(f"{day.isoformat()}T")
    except OSError:
        faults = 0
    words = [what for _, _, what in today]
    return {
        "day": day.isoformat(),
        "sessions": len(logged | missed),
        "logged": len(logged),
        "unsure": unsure,
        "own": tally(own, blocked, unread[True]),
        "helpers": tally(helpers, blocked, unread[False]),
        "unread": len(unread[True] | unread[False]),
        "failed": words.count("failed reply"),
        "interrupted": words.count("interrupted reply"),
        "on_minutes": minutes(on),
        "paused_minutes": minutes(paused),
        "day_minutes": minutes([(start, end)]),
        "problems": faults,
    }


def plural(n, word, many=None):
    return f"{n:,} {word if n == 1 else many or word + 's'}"


def were(n):
    return "was" if n == 1 else "were"


def length(n):
    return plural(round(n / 60), "hour") if n >= 120 else plural(n, "minute")


def did(who, t):
    """What one side did that day, or nothing if it did nothing."""
    ran, blocked, unknown = t["ran"], t["blocked"], t["not_known"]
    if not (ran or blocked or unknown):
        return []
    if ran is None:
        return [f"{who} asked for {plural(unknown, 'action')}. How many ran isn't known."]
    text = f"{who} ran {plural(ran, 'action')}"
    if blocked:
        text += f", and {blocked:,}{' more' if ran else ''} {were(blocked)} blocked"
    elif not unknown:
        text += " and none was blocked"
    more = [f"Whether {unknown:,} more ran isn't known."] if unknown else []
    return [text + ".", *more]


def sentence(d):
    """The day in one line. Numbers and fixed words only, so it's safe to read anywhere."""
    missed = d["sessions"] - d["logged"]
    if d["unsure"]:
        out = [f"{plural(d['logged'], 'session')} logged. Whether any was missed isn't known."]
    elif not d["sessions"]:
        out = ["No AI session finished a reply while the log was on."]
    else:
        out = [
            f"{d['logged']} of {plural(d['sessions'], 'session')} logged"
            + (f", so {missed} missed." if missed else ".")
        ]
    out += did("Claude", d["own"]) + did("Its helpers", d["helpers"])
    if d["unread"]:
        out.append(
            f"Claude Code's own notes are missing for {plural(d['unread'], 'session')}, "
            "so what was done there isn't known."
        )
    for how in ("interrupted", "failed"):
        if d[how]:
            verb = f" {were(d[how])} interrupted." if how == "interrupted" else " failed."
            out.append(plural(d[how], "reply", "replies") + verb)
    if d["on_minutes"] + d["paused_minutes"] < d["day_minutes"] - 1:
        out.append(f"The log was on for {length(d['on_minutes'])} that day.")
    if d["paused_minutes"]:
        out.append(f"It was paused for {length(d['paused_minutes'])}.")
    if d["problems"]:
        out.append(f"The script had {plural(d['problems'], 'problem')}.")
    return f"Signal, {nice_day(date.fromisoformat(d['day']))}: " + " ".join(out)


def replaceable(path):
    """True if a file is new, empty or holds only Signal's own line, so nothing else is lost."""
    if not path.exists():
        return path.parent.is_dir()
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return False
    return not text or (text.startswith("Signal, ") and "\n" not in text)


def send(line, path):
    if not replaceable(path):
        raise FileExistsError
    # Written in place, so a synced folder sees a new version and not a new file.
    path.write_text(line + "\n", encoding="utf-8")


def count(whole=False):
    with open(HOME / "count.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if whole else fcntl.LOCK_NB))
        except OSError:
            return  # another session is already counting
        state = load()
        for day in due(state, now(), whole):
            # A day starts where the last one ended, so a flight can't count hours twice.
            start = when(state["upto"]) if state.get("upto") else midnight(day)
            end = midnight(day + timedelta(days=1))
            facts = measure(day, start, end, lines())
            write(what="day", **facts)
            state = update(counted=day.isoformat(), upto=end.isoformat(), line=sentence(facts))
            if state.get("copy"):
                try:
                    send(state["line"], Path(state["copy"]))
                except OSError as error:
                    problem("copy", error)


def count_politely():
    try:
        os.nice(10)  # let everything else go first
    except OSError:
        pass
    count()


def verdict(log):
    """The rule agreed before the trial: keep it if nothing was missed and it told you something."""
    last = max((i for i, x in enumerate(log) if x["what"] == "on"), default=0)
    days = {x["day"]: x for x in log[last:] if x["what"] == "day"}
    missed = sum(d["logged"] < d["sessions"] for d in days.values())
    unsure = sum(d["unsure"] for d in days.values())
    marks = len({x.get("day") for x in log[last:] if x["what"] == "mark"})
    if missed or marks < MARKS_TO_KEEP:
        ending = "it comes off"
    else:
        ending = "it stays" if days and not unsure else "that isn't enough to decide"
    return (
        f"{plural(len(days), 'day')} counted, {missed} with a session missing"
        f"{f' and {unsure} not known' if unsure else ''}. "
        f"You marked {plural(marks, 'line')} as new to you. By the rule you set, {ending}."
    )


# What you run yourself


def settings_file(state):
    return Path(os.path.realpath(state.get("settings") or CLAUDE / "settings.json"))


def without_ours(config):
    """The same settings with Signal's own entries taken out, and whether there were any."""
    hooks, found = {}, False
    for event, groups in (config.get("hooks") or {}).items():
        for group in groups:
            others = [h for h in group["hooks"] if OURS not in str(h.get("command"))]
            found = found or len(others) < len(group["hooks"])
            if others:
                hooks.setdefault(event, []).append({**group, "hooks": others})
    if hooks:
        return {**config, "hooks": hooks}, found
    return {name: value for name, value in config.items() if name != "hooks"}, found


def change_settings(path, add):
    """Put Signal's entries into Claude Code's settings or take them out, and touch nothing else."""
    before = path.read_text(encoding="utf-8") if path.exists() else "{}"
    config, found = without_ours(json.loads(before))  # an unreadable file stops here, unchanged
    saved = HOME / "settings-before.json"
    if add:
        if not found:
            swap(saved, before)
        hooks = config.setdefault("hooks", {})
        for event in EVENTS:
            entry = {"type": "command", "command": COMMAND, "timeout": 5}
            hooks.setdefault(event, []).append({"hooks": [entry]})
    elif not found:
        return False
    after = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    if not add:
        try:  # if nothing else has changed since, give back the very same file
            old = saved.read_text(encoding="utf-8")
            after = old if without_ours(json.loads(old)) == (config, False) else after
        except (OSError, ValueError):
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    access = path.stat().st_mode & 0o777 if path.exists() else 0o600
    swap(path, after, access)
    return found


def too_old():
    """The version your terminal starts, if it's too old for this."""
    claude = shutil.which("claude")
    if not claude:
        return None
    try:
        answer = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=20)
        version = re.search(r"\d+\.\d+\.\d+", answer.stdout).group()
    except (OSError, subprocess.SubprocessError, AttributeError):
        return None
    return version if tuple(map(int, version.split("."))) < NEEDS else None


def turn_on(copy=None):
    state, at = load(), now()
    if status(state, at) == "paused":
        return "Signal is paused. To carry on, run this script with resume."
    if status(state, at) == "on":
        return f"Signal is already on, until {nice_day(when(state['ends']))}."
    old = too_old()
    if old:
        return (
            f"Your terminal starts Claude Code {old}, which is too old to report an interrupted "
            "reply. Run `claude update` first, then this again. Nothing has changed."
        )
    if copy and not replaceable(Path(copy)):
        return (
            f"Signal can't use {copy}. Its folder has to exist, and the file has to be new or "
            "empty, because each day's line replaces what's in it. Nothing has changed."
        )
    ends, settings = at + timedelta(days=DAYS), settings_file({})
    print(
        PAGE.format(
            days=DAYS,
            log=LOG,
            home=HOME,
            settings=settings,
            events=len(EVENTS),
            ends=nice_day(ends),
            copy=COPY.format(copy=copy) if copy else "",
        )
    )
    try:
        answer = input("Type yes to switch it on: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != "yes":
        return "Left off. Nothing has changed."
    HOME.mkdir(mode=0o700, exist_ok=True)
    os.chmod(HOME, 0o700)
    if os.path.abspath(__file__) != str(HOME / "signal_log.py"):
        shutil.copyfile(__file__, HOME / "signal_log.py")
    change_settings(settings, add=True)
    try:
        write(what="on", until=ends.isoformat(timespec="seconds"))
        update(
            ends=ends.isoformat(timespec="seconds"),
            settings=str(settings),
            copy=copy,
            counted=(at.date() - timedelta(days=1)).isoformat(),
            **dict.fromkeys(("paused", "upto", "line", "shown")),
        )
    except BaseException:
        change_settings(settings, add=False)  # all of it or none of it
        raise
    return f"Signal is on until {nice_day(ends)}. Your next Claude Code session will say so."


def turn_off():
    state, out = load(), ["Signal was already off."]
    if status(state, now()) != "off":
        # First of all, stop. Whatever goes wrong after this, nothing more is logged.
        update(paused=now().isoformat(timespec="seconds"))
        try:
            count(whole=True)
        except Exception as error:
            problem("count", error)
        write(what="off")
        update(ends=None, paused=None)
        shutil.rmtree(UNSAID, ignore_errors=True)
        out = ["Signal is off.", verdict(lines())]
        out.append(f"The log stays at {LOG}. Delete {HOME} to remove it.")
    settings = settings_file(state)
    try:
        if change_settings(settings, add=False) and len(out) == 1:
            out.append(f"It had left its entries in {settings}. They're gone now.")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        out.append(
            f"Its entries are still in {settings}, because that file couldn't be changed "
            f"({type(error).__name__}). They do nothing now. Once it can be changed, run off again."
        )
    return "\n".join(out)


def pause(stop):
    state = load()
    current = status(state, now())
    if current not in ("on", "paused"):
        return "Signal isn't on."
    if stop == (current == "paused"):
        return f"Signal is already {current}."
    update(paused=now().isoformat(timespec="seconds") if stop else None)
    write(what="pause" if stop else "resume")
    return "Paused. The gap will show in the log." if stop else "Logging again."


def mark():
    last = next((x["day"] for x in reversed(lines()) if x["what"] == "day"), None)
    day = load().get("shown") or last
    if not day:
        return "There's no daily line yet."
    write(what="mark", day=day)
    return f"Marked {nice_day(date.fromisoformat(day))} as new to you."


def show():
    state, log = load(), lines()
    current = status(state, now())
    until = f" until {nice_day(when(state['ends']))}" if current == "on" else ""
    out = [f"Signal is {current}{until}. The log holds {plural(len(log), 'line')}: {LOG}"]
    out += [sentence(x) for x in log if x["what"] == "day"][-DAYS - 1 :]
    out += [
        f"{when(x['at']):%d %b %H:%M}  {x['what']:<18} {x.get('folder') or 'not known':<28} "
        f"{x.get('model') or 'model not known'}"
        for x in log
        if x["what"] == "start" or x["what"].endswith("reply")
    ][-12:]
    seen(state)
    return "\n".join(out)


def main(args):
    command = args[0] if args else "show"
    if command in ("hook", "count"):
        try:
            hook() if command == "hook" else count_politely()
        except Exception as error:
            problem(command, error)
        return 0
    if command in ("on", "off", "pause", "resume") and not sys.stdin.isatty():
        print("Run this yourself in Terminal. Claude shouldn't switch its own log on or off.")
        return 1
    try:
        return run(command, args)
    except (KeyboardInterrupt, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"That didn't work ({type(error).__name__}: {clean(error, 160)}).")
        print(f"Signal is {status(load(), now())}.")
        return 1


def run(command, args):
    if command == "on":
        copy = args[args.index("--copy") + 1] if "--copy" in args[:-1] else None
        print(turn_on(os.path.abspath(os.path.expanduser(copy)) if copy else None))
    elif command == "off":
        print(turn_off())
    elif command in ("pause", "resume"):
        print(pause(command == "pause"))
    elif command == "mark":
        print(mark())
    elif command == "show":
        print(show())
    else:
        print(__doc__.strip())
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
