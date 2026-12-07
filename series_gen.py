"""series_gen.py - multi-part "3 AM text" horror series (video jaisa style).

Har run:
  python series_gen.py          -> aaj ka PART likhta hai -> script.json  (series.json mein jo story chal rahi hai usi ka agla part;
                                   story khatam ho chuki ho to Gemini bilkul NAYI story (3-5 parts) banata hai)
  python series_gen.py commit   -> upload kamyab hone ke BAAD chalao: series.json mein part aage barhata hai.
                                   (upload fail ho to commit nahi hota, kal wahi part dobara banega - koi part miss nahi hota)

Story ka ending har part par A/B poll hota hai; agla part bible ke 'canon' option se shuru hota hai.
Offline test (bina internet): ALLOW_FALLBACK=1 python series_gen.py
"""
import datetime
import json
import os
import random
import re
import sys
import time

import requests

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELS = [m for m in [os.environ.get("GEMINI_MODEL"), "gemini-2.5-flash", "gemini-flash-latest", "gemini-2.5-flash-lite"] if m]
STATE, OUT, HISTORY = "series.json", "script.json", "history.json"
PART_CHOICES = [3, 4, 4, 5]                       # story kitne parts ki hogi (random)
MIN_SEC, MAX_SEC = 38.0, 120.0                    # ek part ki lambai (anumaan)
WPS = 2.85                                        # narrator ke alfaaz / second

KINDS = ("phone", "room", "card", "poll", "end")
BGS = ("bedroom", "hallway", "door", "bathroom", "kitchen", "stairs", "street", "under_bed", "living", "dark")
HEROES = ("none", "lying", "sitting", "standing", "peek", "closeup")
EXPRS = ("neutral", "scared", "shocked", "whisper", "blank")
EYES = ("none", "door", "under_bed", "window", "corner", "hallway", "behind")
FX = ("none", "shake", "flicker", "glitch", "flash", "slow_zoom")
SFX = ("none", "buzz", "knock", "heartbeat", "thud", "whoosh", "ping", "gasp", "click", "doorbell", "rise", "punch", "cricket", "scratch")

THEMES = [  # (device/hook, rule-style) - nayi story ka beej; Gemini inhe apne tareeqe se badal sakta hai
    "your own phone number texts you at 3 AM with rules you must obey",
    "a delivery app notification says your order was left INSIDE your house",
    "your smart-home app shows motion in a room you are standing in",
    "a voicemail transcript arrives from you, dated tomorrow",
    "a group chat of your family adds a member called 'Home'",
    "your baby-monitor style camera app shows your bed with someone sleeping in it",
    "a ride-share app says your driver has arrived - to your bedroom window",
    "your phone's 'Find My' shows a device moving inside your own walls",
    "a neighbour texts 'stop waving at me from the attic' - you have no attic",
    "autocorrect keeps changing your texts to warnings",
    "a missed call from Mom at 3:07 AM - but Mom's phone is on the table beside you",
    "your alarm app has a new alarm you never set, labelled 'DON'T LET IT FINISH'",
]
TONES = ["slow-burn dread", "paranoid and claustrophobic", "quiet, wrong, uncanny", "fast, panicked, rule-driven"]


def S(**k):
    return {"type": "STRING", **k}


def part_schema(strict=True):
    s = lambda **k: S(**{a: b for a, b in k.items() if strict or a != "enum"})
    msg = {"type": "OBJECT", "properties": {"who": s(enum=["them", "me"]), "text": S()}, "required": ["who", "text"]}
    sc = {"type": "OBJECT", "properties": {
        "kind": s(enum=list(KINDS)), "narration": S(), "bg": s(enum=list(BGS)), "hero": s(enum=list(HEROES)), "expr": s(enum=list(EXPRS)),
        "eyes": s(enum=list(EYES)), "fx": s(enum=list(FX)), "sfx": s(enum=list(SFX)),
        "phone_mode": s(enum=["messages", "lock"]), "contact": S(), "avatar": S(), "stamp": S(), "notif_title": S(), "notif_text": S(),
        "messages": {"type": "ARRAY", "items": msg}, "typing": {"type": "BOOLEAN"}, "circle": S(),
        "card_text": S(), "card_style": s(enum=["plain", "bubble"]), "poll_a": S(), "poll_b": S()},
        "required": ["kind", "narration"]}
    return {"type": "OBJECT", "properties": {"recap": S(), "hook": S(), "scenes": {"type": "ARRAY", "items": sc}}, "required": ["recap", "scenes"]}


def bible_schema():
    part = {"type": "OBJECT", "properties": {"beat": S(), "cliff": S(), "option_a": S(), "option_b": S(), "canon": S(enum=["A", "B"])},
            "required": ["beat", "cliff", "option_a", "option_b", "canon"]}
    return {"type": "OBJECT", "properties": {"title": S(), "premise": S(), "hud_label": S(), "clock_start": S(), "hero_detail": S(), "threat": S(), "ending": S(),
                                             "tags": {"type": "ARRAY", "items": S()}, "parts": {"type": "ARRAY", "items": part}},
            "required": ["title", "premise", "hud_label", "clock_start", "threat", "ending", "parts"]}


STYLE_GUIDE = """STYLE (copy the FEEL, never copy any existing story):
- Vertical horror mini-series, ~60-90 s per part, narrated in SECOND PERSON PRESENT TENSE ("You wake up at 3:12 AM. Your phone buzzes.").
- Visuals are dark flat 2D: a pale round-headed character (YOU) in a dark room, close-ups of a PHONE showing a message thread (the main device is ALWAYS a phone message thread / lock screen), glowing eyes in the dark, a door with light under it.
- Fear comes from SPECIFIC, checkable details and RULES the messages give ("Don't get out of bed.", "In 10 seconds you'll hear Mom call your name. Don't answer."), small lies the sender gets caught in, and a logical gut-punch twist.
- Narration lines are SHORT (3-12 words), punchy, one idea each. Messages on screen are short too. No gore, no real brands, no real people, nothing sexual, nothing that glorifies self-harm."""


def bible_prompt(n, theme, tone, recent):
    return (f"You are the head writer of a daily horror/suspense Shorts series. Create the BIBLE of ONE brand-new story told in exactly {n} parts (one part per day).\n{STYLE_GUIDE}\n\n"
            f"Seed idea (reinterpret freely, make it fresh): {theme}. Tone: {tone}.\n"
            f"Rules for the bible:\n- title: 3-6 words, intriguing, NOT containing 'Part'.\n- premise: 2 sentences.\n- hud_label: short top-left label for the screen (e.g. 'FROM: ME', 'UNKNOWN NUMBER', 'HOME APP').\n"
            f"- clock_start: a time like '3:12 AM' (the on-screen clock runs through the whole story).\n- hero_detail: one concrete physical detail about YOU that the threat knows (e.g. 'gray shirt with a hole in the left sleeve').\n"
            f"- threat: what it really is and what it wants (hidden until late).\n- parts: exactly {n} items. Each: beat (what happens), cliff (the cliffhanger the part ends on), option_a / option_b (two short choices for viewers, max 6 words each, both tempting and both scary), canon (A or B = which one the next part continues from). The LAST part has a resolution/twist instead of a cliffhanger: give option_a/option_b as the two possible fates and canon the one that happens.\n"
            f"- ending: the final twist in one sentence.\n- tags: 6-8 lowercase hashtag words without #.\n"
            f"Do NOT resemble these past stories: {recent[-30:]}\nReturn JSON only.")


def part_prompt(bible, part, total, recaps, choice):
    final = part == total
    cur = bible["parts"][part - 1]
    prev = (f"PREVIOUSLY (do not repeat in full): {' | '.join(recaps)}\nViewers' choice that this part continues from: {choice}\n" if part > 1 else "This is PART 1: hook the viewer in the first 3 seconds (a time, a buzz, one impossible detail).\n")
    ending = ("FINAL PART: resolve the story with the twist from the bible ending. Last scene kind='end' (narration = 1 short line like 'Follow. Tomorrow a new nightmare begins.'). Do NOT add a poll."
              if final else f"The LAST scene MUST be kind='poll' with poll_a='{cur['option_a']}' and poll_b='{cur['option_b']}' and narration exactly like 'Comment {cur['option_a']} or {cur['option_b']}' style (max 12 words). The scene BEFORE it is the cliffhanger beat: '{cur['cliff']}'.")
    return (f"You write PART {part} of {total} of the horror Shorts series '{bible['title']}'.\n{STYLE_GUIDE}\n\nSTORY BIBLE: {json.dumps({k: bible[k] for k in bible if k != 'tags'}, ensure_ascii=False)}\n"
            f"THIS PART'S BEAT: {cur['beat']}\n{prev}{ending}\n\n"
            "SCENE RULES:\n- 12-18 scenes, total narration 170-230 words (about 60-85 seconds). EVERY scene narration must be a full sentence of 10-16 words, never just 2-5 words (except one or two short card/shock lines).\n"
            f"- Scene kinds: phone (a phone screen: set contact, avatar=2 letters, stamp like 'Today 3:12 AM', messages[] who=them/me and text; set circle=the exact phrase from a message or the stamp to circle in red for the spooky detail; phone_mode='lock' + stamp shows a lock-screen time AND MUST include notif_title (sender/app, max 3 words) + notif_text (max 12 words) = the exact spooky notification on the lock screen that matches the story topic (never leave a lock screen without a notification); typing=true shows '...'), room (a dark location: bg + hero pose + glowing eyes in the dark), card (big text on grey/black: card_text + card_style plain|bubble, e.g. a single word like 'BUT' or a quote), poll, end.\n"
            "- Mix them: at least 4 phone scenes, 3 room scenes, 1-2 cards. Never 3 identical scene kinds in a row. Narration must be non-empty in EVERY scene and read naturally when the scenes are joined together (each scene = one spoken sentence or fragment).\n"
            "- On a phone scene the narration usually reads out or reacts to the message. Max 4 messages per scene, max 16 words per message.\n"
            "- room scenes: hero lying/sitting only with bg=bedroom; use hero=standing for hallway/kitchen/stairs/street/living/bathroom; hero=peek or closeup for tense face shots; eyes=door/under_bed/window/corner/hallway/behind puts glowing eyes there; fx=shake|flicker|glitch|flash on scares; sfx at the moment (buzz, knock, thud, heartbeat...).\n"
            f"- Keep it consistent: the on-screen clock starts at {bible['clock_start']} in part 1 and keeps moving, so events in later parts happen minutes/hours later in the same night.\n"
            "- recap: ONE sentence (max 25 words) summarizing what happened in THIS part (used for next days). hook: a 4-7 word on-screen hook.\n"
            "Return JSON only.")


# ------------------------------------------------------------------ Gemini
def ask(prompt, sch, max_out=8000, think=1024):
    last = None
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        cfg = {"temperature": 1.0, "maxOutputTokens": max_out, "responseMimeType": "application/json", "responseSchema": sch}
        if "2.5-flash" in model:
            cfg["thinkingConfig"] = {"thinkingBudget": think}
            cfg["maxOutputTokens"] = max_out + think
        for attempt in range(3):
            try:
                r = requests.post(url, headers={"x-goog-api-key": API_KEY}, json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg}, timeout=240)
                if r.status_code == 200:
                    cands = r.json().get("candidates") or []
                    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                    txt = "".join(p.get("text", "") for p in parts).strip()
                    if not txt:
                        last = f"{model}: empty answer"
                        continue
                    return json.loads(re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip())
                last = f"{model}: HTTP {r.status_code} {r.text[:160]}"
                if r.status_code in (400, 401, 403, 404):
                    break
                time.sleep(20 if r.status_code == 429 else 5 * (attempt + 1))
            except Exception as e:
                last = f"{model}: {e}"
                time.sleep(4)
    raise RuntimeError(last)


# ------------------------------------------------------------------ validation
def _txt(s, limit):
    s = re.sub(r"[^\w\s.,!?'\-$%:;…\"()/&@#]", " ", str(s or "").replace("\n", " "))
    s = re.sub(r"\s+", " ", s).strip()
    w = s.split()
    return (" ".join(w[:limit]).rstrip(",;:-") + ("." if len(w) > limit else "")) if len(w) > limit else s


def _pick(v, allowed, default):
    v = str(v or "").strip().lower()
    return v if v in allowed else default


def est_sec(sc):
    return len(sc["narration"].split()) / WPS + 0.55


def clean(raw, bible, part, total, check_len=True, min_phone=3):
    final = part == total
    cur = bible["parts"][part - 1]
    out = []
    for r in (raw.get("scenes") or []):
        narr = _txt(r.get("narration"), 22)
        if not narr:
            continue
        kind = _pick(r.get("kind"), KINDS, "room")
        s = {"kind": kind, "narration": narr, "bg": _pick(r.get("bg"), BGS, "bedroom"), "hero": _pick(r.get("hero"), HEROES, "none"),
             "expr": _pick(r.get("expr"), EXPRS, "neutral"), "eyes": _pick(r.get("eyes"), EYES, "none"), "fx": _pick(r.get("fx"), FX, "none"),
             "sfx": _pick(r.get("sfx"), SFX, "none")}
        if s["bg"] != "bedroom" and s["hero"] in ("lying", "sitting"):
            s["hero"] = "standing"
        if kind == "phone":
            msgs = [{"who": "me" if str(m.get("who")).lower() == "me" else "them", "text": _txt(m.get("text"), 16)} for m in (r.get("messages") or []) if _txt(m.get("text"), 16)][:4]
            mode = "lock" if str(r.get("phone_mode")).lower() == "lock" else "messages"
            if mode == "messages" and not msgs:
                mode = "lock"
            if True:
                av = re.sub(r"[^A-Za-z0-9\u2665]", "", str(r.get("avatar") or ""))[:2].upper()
                contact = _txt(r.get("contact"), 3) or "Unknown"
                s["phone"] = {"mode": mode, "contact": contact, "avatar": av or contact[:2].upper(), "stamp": _txt(r.get("stamp"), 5) or "Today 3:12 AM",
                              "messages": msgs, "typing": bool(r.get("typing")), "circle": _txt(r.get("circle"), 5)}
                if mode == "lock":                                                      # lock screen par story-topic wali notification
                    nt = _txt(r.get("notif_text"), 12) or (msgs[-1]["text"] if msgs else "")
                    if nt:
                        s["phone"]["notif"] = {"title": _txt(r.get("notif_title"), 3) or contact, "text": nt}
        if kind == "card":
            ct = _txt(r.get("card_text"), 16)
            if not ct:
                kind = s["kind"] = "room"
            else:
                s["card"] = {"text": ct, "style": "bubble" if str(r.get("card_style")).lower() == "bubble" else "plain", "circle": _txt(r.get("circle"), 3)}
        if kind in ("poll", "end"):
            s["kind"] = kind
        out.append(s)
    if len(out) < 8:
        raise ValueError(f"sirf {len(out)} scenes")
    # poll/end sirf aakhri scene ho sakta hai
    for s in out[:-1]:
        if s["kind"] in ("poll", "end"):
            s["kind"] = "card"
            s["card"] = {"text": s["narration"].upper(), "style": "plain", "circle": ""}
    last = out[-1]
    if final:
        last["kind"] = "end"
        last.update(bg="dark", hero="none", eyes="none")
    else:
        last["kind"] = "poll"
        last["poll"] = {"a": _txt(cur["option_a"], 6), "b": _txt(cur["option_b"], 6)}
        last["narration"] = _txt(f"Comment A or B. {last['narration']}" if not re.search(r"comment", last["narration"], re.I) else last["narration"], 14)
        last.update(bg=out[-2]["bg"] if out[-2]["bg"] != "dark" else "bedroom", hero="none")
    if out[0]["kind"] in ("card",):
        out[0]["kind"] = "room"
    nph = sum(1 for s in out if s["kind"] == "phone")
    if nph < min_phone:
        raise ValueError(f"only {nph} phone scenes, need at least {min_phone}; make more scenes kind='phone' with messages")
    tot = sum(est_sec(s) for s in out)
    if check_len and not MIN_SEC <= tot <= MAX_SEC:
        words = sum(len(s["narration"].split()) for s in out)
        raise ValueError(f"narration too {'short' if tot < MIN_SEC else 'long'}: {words} words in {len(out)} scenes (~{tot:.0f}s). Need total narration 170-230 words, 12-18 scenes, about 12-15 words per scene")
    return out


# ------------------------------------------------------------------ series state
def load_json(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def new_bible(hist):
    n = random.choice(PART_CHOICES)
    recent = [h.get("topic", "") for h in hist]
    err = ""
    for attempt in range(5):
        theme, tone = random.choice(THEMES), random.choice(TONES)
        try:
            b = ask(bible_prompt(n, theme, tone, recent) + (f"\nPrevious attempt failed: {err}. Fix it." if err else ""), bible_schema())
            parts = b.get("parts") or []
            if len(parts) != n:
                raise ValueError(f"{len(parts)} parts mile, {n} chahiye")
            for p in parts:
                p["canon"] = "A" if str(p.get("canon")).upper() == "A" else "B"
                p["option_a"], p["option_b"] = _txt(p["option_a"], 6), _txt(p["option_b"], 6)
            b["title"] = _txt(b["title"], 7)
            b["hud_label"] = _txt(b.get("hud_label") or "UNKNOWN", 3).upper()
            if not re.match(r"^\d{1,2}:\d{2}\s?(AM|PM)$", str(b.get("clock_start", "")).strip(), re.I):
                b["clock_start"] = "3:12 AM"
            b["tags"] = [re.sub(r"[^a-z0-9]", "", str(t).lower()) for t in (b.get("tags") or [])][:8]
            return b, theme
        except Exception as e:
            err = str(e)
            print(f"bible attempt {attempt + 1} failed: {err}")
            time.sleep(3)
    raise RuntimeError("bible nahi ban saki: " + err)


# offline test ke liye (ALLOW_FALLBACK=1): choti 3-part bible + part 1
FB_BIBLE = {"title": "Motion In The Bedroom", "premise": "Your home app reports motion in the bedroom while you are on the couch. Someone is asleep in your bed.", "hud_label": "HOME APP",
            "clock_start": "3:12 AM", "hero_detail": "blue mug with a chipped handle", "threat": "a copy of you that has been living in your house since 11 PM", "ending": "You were the copy.",
            "tags": ["horror", "scarystory", "creepy", "storytime", "shorts", "nightmare"],
            "parts": [{"beat": "Motion alert in a room you are not in", "cliff": "the bedroom door opens by itself", "option_a": "Open the door", "option_b": "Leave the house", "canon": "B"},
                      {"beat": "Outside, the app keeps updating", "cliff": "the app shows you leaving the house", "option_a": "Go back in", "option_b": "Call the police", "canon": "A"},
                      {"beat": "Resolution", "cliff": "the twist", "option_a": "Wake up", "option_b": "Stay", "canon": "A"}]}


def _P(contact, av, stamp, msgs, circle="", typing=False, mode="messages"):
    return {"kind": "phone", "phone_mode": mode, "contact": contact, "avatar": av, "stamp": stamp, "messages": [{"who": w, "text": t} for w, t in msgs], "circle": circle, "typing": typing}


def fallback_part():
    R = lambda n, bg, hero="standing", expr="neutral", eyes="none", fx="none", sfx="none": {"kind": "room", "narration": n, "bg": bg, "hero": hero, "expr": expr, "eyes": eyes, "fx": fx, "sfx": sfx}
    sc = [dict(_P("Home App", "HA", "Thursday, November 13", [("them", "Motion detected: Bedroom")], mode="lock"), narration="3:12 AM. You fall asleep on the couch.", sfx="none"),
          dict(_P("Home App", "HA", "Today 3:12 AM", [("them", "Motion detected: Bedroom")], circle="Bedroom"), narration="Your phone buzzes. Motion in the bedroom.", sfx="buzz"),
          R("But you live alone.", "living", "sitting", "scared"),
          dict(_P("Home App", "HA", "Today 3:12 AM", [("them", "Motion detected: Bedroom"), ("them", "Clip ready. Tap to view.")], typing=True), narration="A video clip appears.", sfx="ping"),
          R("Someone is sleeping in your bed.", "bedroom", "lying", "blank", "none", "slow_zoom"),
          dict(_P("Home App", "HA", "Today 3:13 AM", [("them", "Resident detected: asleep since 11:04 PM.")], circle="asleep since 11:04 PM"), narration="The app says they have been there since eleven.", sfx="buzz"),
          {"kind": "card", "narration": "But.", "card_text": "BUT", "card_style": "plain"},
          dict(_P("Unknown", "?", "Today 3:14 AM", [("them", "Don't go in. It heard you wake up."), ("them", "It is wearing your blue mug.")], circle="your blue mug"), narration="A message arrives. Don't go in.", sfx="buzz"),
          R("Footsteps down the hallway.", "hallway", "standing", "scared", "hallway", "flicker", "heartbeat"),
          R("Then the knob turns.", "door", "none", "neutral", "door", "shake", "knock"),
          dict(_P("Home App", "HA", "Today 3:15 AM", [("them", "Bedroom door: OPEN"), ("them", "Resident is awake.")], circle="OPEN"), narration="The door sensor says open.", sfx="buzz"),
          R("It is standing right behind you.", "living", "peek", "shocked", "behind", "glitch", "gasp"),
          {"kind": "poll", "narration": "Comment A or B.", "bg": "living"}]
    return {"recap": "A home app reports motion in your bedroom; someone is asleep in your bed and the bedroom door opens.", "hook": "Someone Is In Your Bed", "scenes": sc}


def _clock_s(txt):
    m = re.match(r"^(\d{1,2}):(\d{2})\s?(AM|PM)$", str(txt).strip(), re.I)
    if not m:
        return 3 * 3600 + 12 * 60
    h, mi, ap = int(m.group(1)) % 12, int(m.group(2)), m.group(3).upper()
    return (h + (12 if ap == "PM" else 0)) * 3600 + mi * 60


def build_description(bible, part, total, recap, final):
    nxt = "New story starts tomorrow." if final else f"Part {part + 1} tomorrow - your comment decides what happens."
    tags = " ".join("#" + t for t in (bible.get("tags") or [])[:6])
    return (f"{bible['title']} - Part {part}/{total}\n{recap}\n\n{nxt} Follow so you don't miss the next part.\n\n{tags} #horror #scarystories #storytime #series #shorts").strip()


def generate():
    if os.path.exists(OUT):
        os.remove(OUT)
    hist = load_json(HISTORY, [])
    st = load_json(STATE, {})
    fb = False
    if not st.get("bible") or st.get("next_part", 1) > len(st["bible"]["parts"]):
        if API_KEY:
            bible, theme = new_bible(hist)
            st = {"bible": bible, "theme": theme, "next_part": 1, "recaps": [], "choice": "", "started": datetime.date.today().isoformat()}
        elif os.environ.get("ALLOW_FALLBACK"):
            st, fb = {"bible": FB_BIBLE, "next_part": 1, "recaps": [], "choice": ""}, True
        else:
            sys.exit("ERROR: GEMINI_API_KEY nahi - nayi story nahi ban sakti")
        print(f"NEW STORY: {st['bible']['title']} ({len(st['bible']['parts'])} parts)")
    bible, part = st["bible"], st["next_part"]
    total = len(bible["parts"])
    raw, scenes, err = None, None, ""
    if API_KEY and not fb:
        for attempt in range(5):
            try:
                raw = ask(part_prompt(bible, part, total, st["recaps"], st.get("choice", "")) + (f"\nYour previous answer failed: {err}. Fix it." if err else ""), part_schema(strict="HTTP 400" not in err))
                scenes = clean(raw, bible, part, total)
                break
            except Exception as e:
                err = str(e)
                print(f"part attempt {attempt + 1} failed: {err}")
                time.sleep(3)
        if not scenes and raw:
            try:                                  # aakhri koshish: narm rules (kam phone scenes, koi bhi lambai) - part miss hone se behtar
                scenes = clean(raw, bible, part, total, check_len=False, min_phone=1)
                print("WARNING: relaxed rules se part accept kiya")
            except Exception as e:
                print(f"relaxed bhi fail: {e}")
    if not scenes:
        if not os.environ.get("ALLOW_FALLBACK"):
            sys.exit("ERROR: Gemini se part nahi mila (key/quota dekho). Kuch upload nahi hua; state wahi hai, agli run mein wahi part dobara banega.")
        print("ALLOW_FALLBACK -> offline part (state save nahi hogi)")
        fb, raw = True, fallback_part()
        scenes = clean(raw, bible, part, total, check_len=False)
    recap = _txt(raw.get("recap"), 25) or bible["parts"][part - 1]["beat"]
    final = part == total
    title = f"{bible['title']} (Part {part}/{total})"
    d = {"topic": f"{bible['title']} part {part}", "title": title, "description": build_description(bible, part, total, recap, final),
         "tags": (bible.get("tags") or []) + ["horror", "storytime"], "music_mood": "mysterious", "hook_text": _txt(raw.get("hook"), 7),
         "series": {"title": bible["title"], "part": part, "total": total, "final": final, "recap": recap,
                    "choice_next": (bible["parts"][part - 1]["option_a"] if bible["parts"][part - 1]["canon"] == "A" else bible["parts"][part - 1]["option_b"])},
         "hud": {"label": bible["hud_label"], "clock": bible["clock_start"], "weekday": datetime.date.today().strftime("%A").upper(), "speed": 1.8},
         "scenes": scenes}
    d["hud"]["clock_s"] = (_clock_s(bible["clock_start"]) + int(st.get("clock_add", 0))) % 86400     # raat ka waqt parts ke beech aage chalta hai
    d["series"]["clock_add"] = int(sum(est_sec(s) for s in scenes) * d["hud"]["speed"]) + 480        # is part ka waqt + ~8 min ka gap
    json.dump(d, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    if not fb:
        json.dump(st, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)         # bible save (part abhi commit nahi)
        if not any(h.get("title") == title for h in hist if not h.get("video_id")):
            hist.append({"topic": d["topic"], "title": title, "date": datetime.date.today().isoformat()})
            json.dump(hist[-1000:], open(HISTORY, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"SCRIPT: {title} ({len(scenes)} scenes, ~{sum(est_sec(s) for s in scenes):.0f}s)")


def commit():
    d, st = load_json(OUT, None), load_json(STATE, None)
    if not d or not st or not d.get("series"):
        sys.exit("commit: script.json/series.json nahi mile")
    sr = d["series"]
    if st["next_part"] != sr["part"]:
        print(f"commit: state pehle se part {st['next_part']} par hai - kuch nahi badla")
        return
    st["recaps"].append(f"Part {sr['part']}: {sr['recap']}")
    st["choice"] = sr["choice_next"]
    st["clock_add"] = int(st.get("clock_add", 0)) + int(sr.get("clock_add", 0))
    st["next_part"] = sr["part"] + 1
    json.dump(st, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"commit: part {sr['part']}/{sr['total']} done -> agla part {st['next_part']}" + (" (story khatam, kal nayi story)" if sr["final"] else ""))


if __name__ == "__main__":
    commit() if len(sys.argv) > 1 and sys.argv[1] == "commit" else generate()
