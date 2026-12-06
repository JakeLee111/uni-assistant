#!/usr/bin/env python3
"""Handle one Telegram message from Jake.

  reply.py plan   reads request.txt, asks Gemini what to change, writes plan.json + reply.txt
  reply.py apply  applies plan.json to tracker.md (safe to re-run on a fresh checkout), writes `changed`

Gemini only proposes changes as JSON; this script does the editing, so the tracker format stays intact.
If Gemini is unavailable, simple commands still work: done <item>, snooze <item> <date>, undo <item>, report.
"""
import json, os, re, sys, urllib.request, datetime

TRACKER, REPORT, PLAN = "tracker.md", "report.md", "plan.json"
MODELS = [m for m in os.environ.get("GEMINI_MODEL", "gemini-flash-latest,gemini-2.5-flash").split(",") if m]
DUE, COURSE, TYPE, ITEM, POSTED, STATUS, NOTES, SHOWN, ACK = range(1, 10)  # '|'-split columns
TZ = datetime.timezone(datetime.timedelta(hours=7))
TODAY = datetime.datetime.now(TZ).date()


# ---------- tracker table ----------
def rows(lines):
    return [i for i, l in enumerate(lines) if re.match(r"\| (20\d\d-|Date TBA|Week)", l)]

def cells(l):
    c = [x.strip() for x in l.rstrip("\n").split("|")]
    while len(c) < ACK + 2:
        c.insert(len(c) - 1, "")
    return c

def join(c):
    return "| " + " | ".join(c[1:-1]) + " |\n"

def find_item(lines, item):
    """Exact match on the Item column, so a plan still applies if rows moved."""
    for i in rows(lines):
        if cells(lines[i])[ITEM] == item.strip():
            return i
    return None

def words(s):
    return set(w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2)

def fuzzy(lines, key):
    key = key.strip()
    if key.isdigit() and os.path.exists(REPORT):
        m = re.search(rf"^{key}\. (.*)$", open(REPORT).read(), re.M)
        if not m:
            return None
        key = m.group(1)
    kw, best, score = words(key), None, 0
    for i in rows(lines):
        s = len(kw & words(" ".join(cells(lines[i])[COURSE:POSTED])))
        if s > score:
            best, score = i, s
    return best


# ---------- dates ----------
def parse_date(s):
    s = s.strip().lower()
    m = re.match(r"(\d+)d$", s)
    if m:
        return TODAY + datetime.timedelta(days=int(m.group(1)))
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    if s[:3] in days and len(s) <= 9:
        return TODAY + datetime.timedelta(days=(days.index(s[:3]) - TODAY.weekday()) % 7 or 7)
    for f in ("%Y-%m-%d", "%d %b", "%d %B"):
        try:
            d = datetime.datetime.strptime(s if f == "%Y-%m-%d" else s.title(), f)
            return (d.replace(year=TODAY.year) if f != "%Y-%m-%d" else d).date()
        except ValueError:
            pass
    return None


# ---------- Gemini ----------
PROMPT = """You are Jake's university assistant (Stamford International University). Jake replied on Telegram
to his daily deadline report. Work out what he means and return ONLY JSON:

{"changes": [{"item": "<exact Item text from the tracker>", "op": "done|snooze|undo|due|note", "value": "<see below>"}],
 "add": [{"due": "YYYY-MM-DD HH:MM or YYYY-MM-DD", "course": "<short code>", "type": "Assignment|Quiz|Exam|Class|Meeting|Payment|Event|Other", "item": "<short name>"}],
 "reply": "<short plain-text confirmation or answer for a phone, no tables, no markdown>"}

ops:
- done: he finished/submitted/paid/attended it, or says it no longer matters. value: "" (or "missed" if he says he missed it).
- snooze: hide it until a date. value: YYYY-MM-DD (resolve "next week", "Friday", "after midterms" etc. from today).
- undo: clear an earlier done/snooze. value: "".
- due: the due date/time changed. value: "YYYY-MM-DD HH:MM" or "YYYY-MM-DD".
- note: extra info to remember about the item. value: the note.
Rules:
- Numbers like "3" or "#3" refer to the numbered lines of TODAY'S REPORT; map them to the tracker item.
- "item" must be copied exactly from the Item column. If you can't tell which item he means, change nothing and ask in "reply".
- Use "add" only for a new deadline/event he tells you about that is not in the tracker.
- If he only asks a question, answer it in "reply" from the tracker and report, with no changes.
- "reply" lists each change in a few words, e.g. "Done: BSC120 Week 3. Snoozed payment to 20 Dec."
Today is {today} ({weekday}), Asia/Bangkok.

TRACKER (open and recent items; Ack = his earlier done/snooze):
{tracker}

TODAY'S REPORT:
{report}

JAKE'S MESSAGE:
{msg}
"""

def tracker_view(lines):
    out = ["Due | Course | Type | Item | Status | Notes | Ack"]
    for i in rows(lines):
        c = cells(lines[i])
        out.append(" | ".join(c[k] for k in (DUE, COURSE, TYPE, ITEM, STATUS, NOTES, ACK)))
    return "\n".join(out)

def gemini(prompt, audio=None):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("no GEMINI_API_KEY")
    parts = [{"text": prompt}]
    if audio:
        import base64
        parts.append({"inline_data": {"mime_type": "audio/ogg", "data": base64.b64encode(audio).decode()}})
    body = json.dumps({"contents": [{"parts": parts}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}}).encode()
    err = None
    for model in MODELS:
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            r = json.load(urllib.request.urlopen(req, timeout=60))
            text = r["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(re.sub(r"^```(json)?|```$", "", text.strip()).strip())
        except Exception as e:  # try the next model
            err = e
            print(f"{model}: {type(e).__name__} {getattr(e, 'code', '')}", file=sys.stderr)
    raise RuntimeError(f"Gemini unavailable ({type(err).__name__})")


def simple_command(msg, lines):
    """Fallback when Gemini is down: done/snooze/undo <item or number> [date]."""
    m = re.match(r"(?i)^/?(done|snooze|undo)\s+(.+)$", msg)
    if not m:
        return None
    op, arg, value = m.group(1).lower(), m.group(2), ""
    if op == "snooze":
        parts = re.sub(r"(?i)\s+(until|till|for|to)\s+", " ", arg).split()
        for n in (2, 1):
            if len(parts) > n and parse_date(" ".join(parts[-n:])):
                value, arg = parse_date(" ".join(parts[-n:])).isoformat(), " ".join(parts[:-n])
                break
        if not value:
            return {"changes": [], "add": [], "reply": "Usage: snooze <item or number> <date, e.g. fri, 5d, 2026-12-20>"}
    i = fuzzy(lines, arg)
    if i is None:
        return {"changes": [], "add": [], "reply": f"Couldn't match '{arg}' to a tracker item."}
    item = cells(lines[i])[ITEM]
    return {"changes": [{"item": item, "op": op, "value": value}], "add": [], "reply": f"{op.title()}: {item}"}


def plan():
    msg = open("request.txt").read().strip() if os.path.exists("request.txt") else ""
    audio = open("voice.ogg", "rb").read() if os.path.exists("voice.ogg") else None
    if audio:
        msg = (msg + "\n" if msg else "") + ("(Jake sent a VOICE MESSAGE, attached as audio. Transcribe it, act on it, "
               "and start \"reply\" with: Heard: \"<short transcript>\")")
    lines = open(TRACKER).read().splitlines(True)
    report = open(REPORT).read() if os.path.exists(REPORT) else "(none)"
    if not msg:
        p = {"changes": [], "add": [], "reply": ""}
    elif re.match(r"(?i)^/?(report|list)$", msg):
        p = {"changes": [], "add": [], "reply": report}
    else:
        try:
            prompt = PROMPT
            for k, v in (("{today}", TODAY.isoformat()), ("{weekday}", TODAY.strftime("%A")),
                         ("{tracker}", tracker_view(lines)), ("{report}", report), ("{msg}", msg)):
                prompt = prompt.replace(k, v)
            p = gemini(prompt, audio)
        except Exception as e:
            p = (None if audio else simple_command(msg, lines)) or {"changes": [], "add": [], "reply":
                 f"Sorry, {e}. Try again in a minute, or use: done <item>, snooze <item> <date>, undo <item>."}
    p.setdefault("changes", []); p.setdefault("add", []); p.setdefault("reply", "")
    json.dump(p, open(PLAN, "w"), ensure_ascii=False, indent=1)
    open("reply.txt", "w").write(p["reply"] or "Done.")


# ---------- apply ----------
def due_key(s):
    m = re.match(r"(20\d\d-\d\d-\d\d)", s)
    return m.group(1) if m else "9999"

def apply():
    p = json.load(open(PLAN))
    lines = open(TRACKER).read().splitlines(True)
    stamp, missing, n = TODAY.isoformat(), [], 0
    for ch in p.get("changes", []):
        i = find_item(lines, ch.get("item", ""))
        if i is None:
            missing.append(ch.get("item", "?"))
            continue
        c, op, v = cells(lines[i]), ch.get("op"), str(ch.get("value") or "").strip()
        if op == "done":
            c[ACK] = f"{'missed' if v == 'missed' else 'done'} {stamp}"
            c[STATUS] = "❌ missed" if v == "missed" else "✅ done"
        elif op == "snooze" and parse_date(v):
            c[ACK] = f"snoozed until {parse_date(v).isoformat()}"
        elif op == "undo":
            c[ACK] = ""
        elif op == "due" and re.match(r"20\d\d-\d\d-\d\d", v):
            if c[DUE] != v:
                c[NOTES] = (c[NOTES] + "; " if c[NOTES] else "") + f"moved from {c[DUE]} (Jake, {stamp})"
                c[DUE], c[SHOWN] = v, ""
        elif op == "note" and v:
            c[NOTES] = (c[NOTES] + "; " if c[NOTES] else "") + f"Jake {stamp}: {v}"
        else:
            continue
        lines[i] = join(c).replace("|  |", "| |")
        n += 1
    for a in p.get("add", []):
        if not a.get("item") or not re.match(r"20\d\d-\d\d-\d\d", str(a.get("due", ""))):
            continue
        if find_item(lines, a["item"]) is not None:
            continue
        new = join(["", a["due"], a.get("course", ""), a.get("type", "Other"), a["item"].replace("|", "/"),
                    stamp, "⬜", "added by Jake (Telegram)", "", "", ""])
        idx = rows(lines)
        pos = next((i for i in idx if due_key(cells(lines[i])[DUE]) > due_key(a["due"])), idx[-1] + 1)
        lines.insert(pos, new)
        n += 1
    open(TRACKER, "w").write("".join(lines))
    if n:
        open("changed", "w").write("1")
    if missing:
        with open("reply.txt", "a") as f:
            f.write("\n(Couldn't find: " + ", ".join(missing) + ")")
    print(f"applied {n} change(s)")


if __name__ == "__main__":
    {"plan": plan, "apply": apply}[sys.argv[1] if len(sys.argv) > 1 else "plan"]()
