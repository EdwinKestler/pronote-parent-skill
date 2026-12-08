#!/usr/bin/env python3
"""Read-only PRONOTE parent-account reader (digest / alerts / weekly).

Only read requests are ever issued. Nothing is submitted, marked read, justified,
sent or changed in PRONOTE. Children are discovered automatically from the account.

Configuration (environment variables win over the config file):
  PRONOTE_URL, PRONOTE_USERNAME, PRONOTE_PASSWORD, PRONOTE_TZ (IANA zone, optional)
  Config file: credentials.json next to this script (override with PRONOTE_CRED_FILE), JSON:
    {"url": "https://<school>.index-education.net/pronote/parent.html",
     "username": "...", "password": "...", "timezone": "Europe/Paris"}   # timezone optional
  Keep it private: chmod 600. State file: state.json next to this script
  (override with PRONOTE_STATE). --no-save writes nothing at all.

Usage: pronote.py {digest|alerts|weekly} [--text] [--no-save] [--child NAME] [--days N]
Exit codes: 0 ok, 2 login failed, 3 other error (after one retry), 64 usage.
"""
import argparse, datetime as dt, fcntl, hashlib, json, os, re, sys, time, unicodedata
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
CRED_FILE = os.environ.get("PRONOTE_CRED_FILE", os.path.join(BASE, "credentials.json"))
STATE_FILE = os.environ.get("PRONOTE_STATE", os.path.join(BASE, "state.json"))
# --no-save never writes, and the state file is replaced atomically, so dry runs need no lock
# (and create no lock file).


def load_config():
    """Read url/username/password(/timezone) from the config file, overridden by env vars."""
    cfg = {}
    try:
        with open(CRED_FILE) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        pass
    for key, env in (("url", "PRONOTE_URL"), ("username", "PRONOTE_USERNAME"),
                     ("password", "PRONOTE_PASSWORD"), ("timezone", "PRONOTE_TZ")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    return cfg


def _tz():
    name = load_config().get("timezone")
    if name:
        return ZoneInfo(name), name
    local = dt.datetime.now().astimezone().tzinfo
    return None, getattr(local, "key", None) or str(local)


TZ, TZ_NAME = _tz()

TEST_RE = re.compile(
    r"\b(évaluations?|evaluations?|evaluaci[oó]n(?:es)?|contr[oô]les?|controles?|tests?|examens?|exam(?:en|enes|s)?|"
    r"pruebas?|quiz|interro(?:gation)?s?|devoir surveill[ée]|dst?|bac blanc|brevet blanc|parcial(?:es)?|certamen)\b",
    re.I,
)
TEST_RE_CS = re.compile(r"\bDS\b")
# "Année", "Annee", "Año", "Ano", "Year" ... : the whole-school-year period, not a grading period
WHOLE_YEAR_RE = re.compile(r"^\s*(ann[ée]e|a[ñn]o|year|school year|ann[ée]e scolaire)\b", re.I)
HOLIDAY_RE = re.compile(
    r"vacances|p[âa]ques|f[ée]ri[ée]|f[êe]te|cong[ée]|no[ëe]l|toussaint|holiday|feriado|asueto|semana santa|puente|jour de l'an|"
    r"armistice|ascension|pentec[ôo]te|lundi de|mardi de|jour f",
    re.I,
)


class LoginError(Exception):
    pass


# ---------------------------------------------------------------- helpers
def now():
    return (dt.datetime.now(TZ) if TZ else dt.datetime.now()).replace(tzinfo=None)  # PRONOTE datetimes are naive local school time


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def clean(text, n=300):
    if not text:
        return ""
    t = str(text).replace("\xa0", " ").replace("\r", "")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t).strip()
    t = re.sub(r"\s*\n\s*", " / ", t)
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def iso(v):
    if v is None:
        return None
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    return str(v)


def d_of(v):
    if isinstance(v, dt.datetime):
        return v.date()
    return v


def parse_pn(s):
    """PRONOTE raw date string -> datetime (naive)."""
    for f in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s, f)
        except (ValueError, TypeError):
            pass
    return None


def fp(*parts):
    """Stable fingerprint. PRONOTE object ids change on every login, so we hash content instead."""
    h = hashlib.sha1("|".join("" if x is None else str(x) for x in parts).encode("utf-8")).hexdigest()
    return h[:16]


def gid(g):
    return fp("grade", subj(g), g.date, g.grade, g.out_of, g.coefficient, g.comment)


def aid(a):
    return fp("absence", a.from_date, a.to_date)


def did(d):
    return fp("delay", d.date, d.minutes)


def pid(p):
    return fp("punishment", p.given, p.nature, "|".join(p.reasons or []))


def eid(e):
    return fp("evaluation", subj(e), e.date, e.name)


def short_name(full):
    toks = full.split()
    given = [t for t in toks if not t.isupper()]
    return given[0] if given else full


def is_test(*texts):
    t = " ".join(x for x in texts if x)
    return bool(TEST_RE.search(t) or TEST_RE_CS.search(t))


def subj(o):
    s = getattr(o, "subject", None)
    return getattr(s, "name", None) if s is not None and not isinstance(s, str) else s


# ---------------------------------------------------------------- state
class State:
    def __init__(self, save=True):
        self.save = save
        self.lock_file = STATE_FILE + ".lock"
        self.lockf = None
        self.data = {}

    def __enter__(self):
        if self.save:
            self.lockf = open(self.lock_file, "a")
            fcntl.flock(self.lockf, fcntl.LOCK_EX)
        try:
            with open(STATE_FILE) as f:
                self.data = json.load(f)
        except (FileNotFoundError, ValueError):
            self.data = {}
        return self

    def commit(self):
        if not self.save:
            return
        tmp = STATE_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, STATE_FILE)
        os.chmod(STATE_FILE, 0o600)

    def __exit__(self, *a):
        if self.lockf is not None:
            fcntl.flock(self.lockf, fcntl.LOCK_UN)
            self.lockf.close()


# ---------------------------------------------------------------- session
def login():
    import pronotepy

    c = load_config()
    missing = [k for k in ("url", "username", "password") if not c.get(k)]
    if missing:
        raise LoginError("missing configuration: %s (set them in %s or via PRONOTE_* env vars)" % (", ".join(missing), CRED_FILE))
    try:
        cl = pronotepy.ParentClient(c["url"], username=c["username"], password=c["password"])
    except (pronotepy.exceptions.CryptoError,) as e:
        raise LoginError("PRONOTE rejected the login (bad credentials or changed login flow): %s" % type(e).__name__)
    except pronotepy.exceptions.PronoteAPIError as e:
        raise LoginError("PRONOTE login failed: %s" % str(e)[:200])
    except (KeyError, ValueError, TypeError) as e:
        # a refused login returns a response without the expected fields
        raise LoginError("PRONOTE did not accept the login (wrong username/password, or the login flow changed): %s" % type(e).__name__)
    if not cl.logged_in:
        raise LoginError("PRONOTE login failed (credentials rejected)")
    return cl


def with_retry(fn):
    """Run fn(client). On any failure re-login and retry once."""
    last = None
    for attempt in (1, 2):
        try:
            cl = login()
            return fn(cl)
        except LoginError as e:
            last = e
            if attempt == 1:
                time.sleep(2)
                continue
            raise
        except Exception as e:  # expired session, network hiccup, API change
            last = e
            if attempt == 1:
                time.sleep(2)
                continue
            raise
    raise last


# ---------------------------------------------------------------- fetchers
def child_list(cl, only=None):
    out = []
    for ch in cl.children:
        if only and norm(only) not in norm(ch.name) and norm(only) not in norm(ch.class_name):
            continue
        out.append({"obj": ch, "name": ch.name, "first_name": short_name(ch.name), "class": ch.class_name})
    return out


def periods_for(cl, start, end=None):
    """Grading periods (trimesters, semesters, ...) overlapping [start, end] (end default today);
    start=None -> every started grading period.

    PRONOTE lists the grading periods plus often a whole-year period that spans all of them.
    Whole-year periods are dropped when shorter ones exist (items are deduped anyway)."""
    today = now().date()
    end = end or today
    allp = list(cl.periods)
    spans = [(d_of(p.end) - d_of(p.start)).days for p in allp]
    shortest = min(spans) if spans else 0
    res = []
    for p, span in zip(allp, spans):
        covering_by_name = len(allp) > 1 and bool(WHOLE_YEAR_RE.search(p.name or ""))
        covering_by_span = len(allp) > 1 and shortest > 0 and span > 1.8 * shortest
        if covering_by_name or covering_by_span:
            continue  # whole-year (or otherwise covering) period
        ps, pe = d_of(p.start), d_of(p.end)
        if ps > end:
            continue
        if start is not None and pe < start:
            continue
        res.append(p)
    return res


def fetch_school_life(cl, ch, start=None):
    """grades/absences/delays/punishments/evaluations over relevant periods (deduped by id)."""
    cl.set_child(ch["obj"])
    seen = set()
    fids = {"grades": gid, "absences": aid, "delays": did, "punishments": pid, "evaluations": eid}
    out = {k: [] for k in fids}
    for p in periods_for(cl, start):
        for key in out:
            for o in getattr(p, key):
                k = (key, fids[key](o))
                if k in seen:
                    continue
                seen.add(k)
                out[key].append(o)
    return out


def g_item(g):
    return {
        "id": gid(g), "subject": subj(g), "grade": g.grade, "out_of": g.out_of, "class_average": g.average,
        "class_min": g.min, "class_max": g.max, "coefficient": g.coefficient,
        "date": iso(g.date), "comment": g.comment or "",
    }


def a_item(a):
    return {
        "id": aid(a), "from": iso(a.from_date), "to": iso(a.to_date), "hours": a.hours, "days": a.days,
        "justified": bool(a.justified), "reasons": list(a.reasons or []),
    }


def dl_item(d):
    return {"id": did(d), "date": iso(d.date), "minutes": d.minutes, "justified": bool(d.justified),
            "reasons": list(d.reasons or []), "justification": d.justification}


def p_item(p):
    return {
        "id": pid(p), "given": iso(p.given), "nature": p.nature, "reasons": list(p.reasons or []),
        "giver": p.giver, "duration": str(p.duration) if p.duration else None,
        "exclusion": bool(p.exclusion), "homework": p.homework or "", "requires_parent": bool(p.requires_parent),
        "schedule": [iso(getattr(s, "start", s)) for s in (p.schedule or [])],
    }


def ev_item(e):
    return {"id": eid(e), "name": e.name, "subject": subj(e), "date": iso(e.date), "description": e.description or "",
            "teacher": e.teacher}


def hw_item(h):
    return {"id": fp("homework", subj(h), h.date, h.description), "subject": subj(h), "due": iso(h.date), "description": clean(h.description, 600),
            "done": bool(h.done), "looks_like_test": is_test(h.description, subj(h))}


def lesson_item(l):
    return {
        "subject": getattr(l.subject, "name", None) if l.subject else None,
        "start": l.start.strftime("%Y-%m-%d %H:%M"), "end": l.end.strftime("%H:%M") if l.end else None,
        "teacher": l.teacher_name, "room": l.classroom, "canceled": bool(l.canceled),
        "status": l.status, "changed": bool(l.status) and not l.canceled,
        "test": bool(l.test), "detention": bool(l.detention), "exempted": bool(l.exempted),
        "memo": l.memo,
    }


def fetch_lessons(cl, ch, d1, d2):
    cl.set_child(ch["obj"])
    end = dt.datetime.combine(d2, dt.time.max)
    ls = cl.lessons(d1, end) if d1 != d2 else cl.lessons(d1)
    return sorted((lesson_item(l) for l in ls), key=lambda x: (x["start"], x["subject"] or ""))


def fetch_homework(cl, ch, d1, d2):
    cl.set_child(ch["obj"])
    return sorted((hw_item(h) for h in cl.homework(d1, d2)), key=lambda x: (x["due"], x["subject"] or ""))


def fetch_agenda(cl, ch0, start, end):
    """Agenda tab (not exposed by pronotepy): raw read-only 'PageAgenda'. Account-wide."""
    cl.set_child(ch0["obj"])
    user = cl.parametres_utilisateur["dataSec"]["data"]["ressource"]
    w = cl.get_week(dt.datetime.combine(start, dt.time.min))
    w2 = cl.get_week(dt.datetime.combine(end, dt.time.min))
    r = cl.post("PageAgenda", 19, {"domaine": {"_T": 8, "V": "[%d..%d]" % (w, w2)}, "ressource": user,
                                    "Ressource": user, "avecEvenementsAgenda": True})
    out = []
    for e in r["dataSec"]["data"].get("ListeEvenements", []):
        s = parse_pn(e.get("DateDebut", {}).get("V"))
        f = parse_pn(e.get("DateFin", {}).get("V")) or s
        if not s:
            continue
        title = e.get("L") or ""
        whole = bool(e.get("journeeEntiere"))
        council = bool(e.get("estConseilClasse"))
        out.append({
            "title": title, "start": s.isoformat(), "end": f.isoformat() if f else None,
            "all_day": whole, "class_council": council,
            "children": list(e.get("listeEleves") or []),
            "description": clean(e.get("Commentaire"), 300),
            "is_holiday": bool(whole and not council and HOLIDAY_RE.search(title)),
            "looks_like_test": is_test(title),
        })
    return sorted(out, key=lambda x: x["start"])


def agenda_for_child(events, ch):
    n = norm(ch["name"])
    res = []
    for e in events:
        if e["children"] and not any(norm(c) and norm(c) in n for c in e["children"]):
            continue
        res.append(e)
    return res


def in_window(ev, d1, d2):
    s = dt.datetime.fromisoformat(ev["start"])
    f = dt.datetime.fromisoformat(ev["end"]) if ev["end"] else s
    return d_of(s) <= d2 and d_of(f) >= d1


def fetch_informations(cl, with_content=None):
    """Return account-wide informations, deduped by id with the targeted children merged."""
    raw = cl.post("PageActualites", 8, {"modesAffActus": {"_T": 26, "V": "[0..3]"}})["dataSec"]["data"]
    by_id = {}
    for m in raw.get("listeModesAff", []):
        for a in m["listeActualites"]["V"]:
            created = parse_pn(a.get("dateCreation", {}).get("V")) or parse_pn(a.get("dateDebut", {}).get("V"))
            pub = (a.get("public") or {}).get("V") or {}
            target = a.get("prenom") if a.get("genrePublic") == 3 else None
            fid_ = fp("info", a.get("L"), a.get("auteur"), (a.get("dateCreation") or {}).get("V"))
            it = by_id.get(fid_)
            if not it:
                nature = ((a.get("nature") or {}).get("V") or {}).get("L")
                it = by_id[fid_] = {
                    "id": fid_, "title": a.get("L") or "", "author": a.get("auteur"), "category": nature,
                    "date": created.isoformat() if created else None, "read": bool(a.get("lue")),
                    "survey": bool(a.get("estSondage")), "has_attachments": bool((a.get("informationListeContenu") or {}).get("avecPJ")),
                    "children": [], "content": "", "_ref": {"N": a["N"], "genrePublic": a.get("genrePublic"), "public": pub},
                }
            if target and target not in it["children"]:
                it["children"].append(target)
            if not a.get("lue"):
                it["read"] = False
    return sorted(by_id.values(), key=lambda x: x["date"] or "", reverse=True)


def fill_info_content(cl, info, limit=300):
    """Read-only detail fetch (does not mark as read: verified)."""
    from pronotepy.dataClasses import Util

    try:
        r = cl.post("PageActualites", 8, {"actualite": info["_ref"], "genreRequeteActualite": 1, "modeAffActu": 0})
        qs = r["dataSec"]["data"]["detailsActualite"]["listeQuestions"]["V"]
        txt = Util.html_parse(qs[0]["texte"]["V"]) if qs else ""
        info["content"] = clean(txt, limit)
        if not info["title"]:
            info["title"] = clean(txt, 70)
    except Exception as e:  # keep going without a body
        info["content"] = ""
        info["content_error"] = type(e).__name__


def pub_info(i):
    return {k: v for k, v in i.items() if not k.startswith("_")}


def fetch_discussions(cl):
    """All non-trash/draft discussions with their messages (read-only; does not change unread state)."""
    res = []
    for d in cl.discussions():
        if d.labels:
            continue
        msgs = d.messages
        res.append({"id": fp("discussion", d.subject, d.creator, msgs[0].created if msgs else ""), "subject": d.subject or "(no subject)", "creator": d.creator,
                    "unread": d.unread, "closed": d.closed,
                    "messages": [{"id": fp("message", m.author, m.created, m.content[:300]), "author": m.author, "date": m.created.isoformat(),
                                  "content": m.content} for m in msgs]})
    return res


def info_child_label(i):
    return ", ".join(i["children"]) if i["children"] else "all"


# ---------------------------------------------------------------- modes
def mode_digest(cl, args, st):
    t = now()
    today = t.date()
    tomorrow = today + dt.timedelta(days=1)
    hw_end = tomorrow
    while hw_end.weekday() >= 5:  # tomorrow is weekend -> cover through next Monday
        hw_end += dt.timedelta(days=1)
    win = today - dt.timedelta(days=args.days)
    warnings = []
    prev = st.data.get("digest")
    first = prev is None
    kids = child_list(cl, args.child)
    seen_prev = (prev or {}).get("seen", {})
    new_seen = {"grades": {}, "informations": [], "messages": []}
    out_children = []
    for ch in kids:
        sl = fetch_school_life(cl, ch, win - dt.timedelta(days=7))
        hw = fetch_homework(cl, ch, today, hw_end)
        grades_all = sorted(sl["grades"], key=lambda g: g.date or today)
        prev_g = set(seen_prev.get("grades", {}).get(ch["name"], []))
        new_seen["grades"][ch["name"]] = [gid(g) for g in grades_all]
        grades = []
        for g in grades_all:
            recent = d_of(g.date) >= win
            newly = (not first) and gid(g) not in prev_g
            if recent or newly:
                it = g_item(g)
                it["new_since_last_digest"] = newly
                grades.append(it)
        lessons = fetch_lessons(cl, ch, today, today)
        out_children.append({
            "name": ch["name"], "first_name": ch["first_name"], "class": ch["class"],
            "homework_today": [h for h in hw if h["due"] == today.isoformat()],
            "homework_next": [h for h in hw if h["due"] != today.isoformat()],
            "homework_next_covers_until": hw_end.isoformat(),
            "timetable_today": lessons,
            "timetable_alerts": [l for l in lessons if l["canceled"] or l["changed"] or l["test"] or l["detention"]],
            "new_grades": grades,
            "absences": [a_item(a) for a in sl["absences"] if d_of(a.to_date) >= win],
            "delays": [dl_item(d) for d in sl["delays"] if d_of(d.date) >= win],
            "punishments": [p_item(p) for p in sl["punishments"] if p.given and d_of(p.given) >= win],
        })
    # account-wide
    infos = fetch_informations(cl)
    prev_info = set(seen_prev.get("informations", []))
    since_info = (t - dt.timedelta(days=args.days)).isoformat()
    new_infos = [i for i in infos if (i["id"] not in prev_info if not first else (i["date"] or "") >= since_info)]
    new_infos = new_infos[: args.max_items]
    for i in new_infos:
        fill_info_content(cl, i)
    discs = fetch_discussions(cl)
    prev_msg = set(seen_prev.get("messages", []))
    new_msgs = []
    for d in discs:
        for m in d["messages"]:
            if m["author"] is None:  # sent by the parent account itself
                continue
            if (m["id"] not in prev_msg) if not first else (m["date"] >= since_info):
                new_msgs.append({"discussion": d["subject"], "author": m["author"], "date": m["date"],
                                 "content": clean(m["content"]), "unread": d["unread"] > 0})
    new_msgs.sort(key=lambda x: x["date"], reverse=True)
    events = []
    try:
        ag = fetch_agenda(cl, kids[0], today, today + dt.timedelta(days=7))
        events = [e for e in ag if in_window(e, today, today + dt.timedelta(days=7))]
    except Exception as e:
        warnings.append("agenda unavailable: %s" % type(e).__name__)
    new_seen["informations"] = [i["id"] for i in infos]
    new_seen["messages"] = [m["id"] for d in discs for m in d["messages"]]
    st.data["digest"] = {"last_run": t.isoformat(), "seen": new_seen}
    return {
        "mode": "digest", "generated_at": t.isoformat(timespec="seconds"), "timezone": TZ_NAME,
        "date": today.isoformat(), "first_digest": first,
        "since": (prev or {}).get("last_run") or since_info,
        "children": out_children,
        "account": {
            "unread_informations": sum(1 for i in infos if not i["read"]),
            "unread_discussions": sum(1 for d in discs if d["unread"] > 0),
            "new_informations": [pub_info(i) for i in new_infos],
            "new_messages": new_msgs[: args.max_items],
            "agenda_next_7_days": events,
        },
        "warnings": warnings,
    }


def mode_alerts(cl, args, st):
    t = now()
    prev = st.data.get("alerts")
    seeded_now = prev is None
    kids = child_list(cl, args.child)
    cur = {"children": {}, "informations": [], "messages": []}
    items = []
    for ch in kids:
        sl = fetch_school_life(cl, ch, None)
        key = ch["name"]
        c = cur["children"][key] = {
            "grades": [gid(g) for g in sl["grades"]], "absences": [aid(a) for a in sl["absences"]],
            "delays": [did(d) for d in sl["delays"]], "punishments": [pid(p) for p in sl["punishments"]],
        }
        pc = (prev or {}).get("children", {}).get(key, {})
        for g in sl["grades"]:
            if gid(g) not in pc.get("grades", []):
                gi = g_item(g)
                items.append({"child": key, "type": "grade", "date": gi["date"], "title": gi["subject"],
                              "content": "%s/%s (class avg %s)%s" % (gi["grade"], gi["out_of"], gi["class_average"],
                                                                      " — " + gi["comment"] if gi["comment"] else ""),
                              "id": gid(g), "data": gi})
        for a in sl["absences"]:
            if aid(a) not in pc.get("absences", []):
                ai = a_item(a)
                items.append({"child": key, "type": "absence", "date": ai["from"], "title": "Absence (%s)" % ai["hours"],
                              "content": "%s → %s, %s%s" % (ai["from"], ai["to"], "justified" if ai["justified"] else "NOT justified",
                                                             ", " + "; ".join(ai["reasons"]) if ai["reasons"] else ""),
                              "id": aid(a), "data": ai})
        for d in sl["delays"]:
            if did(d) not in pc.get("delays", []):
                di = dl_item(d)
                items.append({"child": key, "type": "delay", "date": di["date"], "title": "Delay (%s min)" % di["minutes"],
                              "content": "%s, %s%s" % (di["date"], "justified" if di["justified"] else "NOT justified",
                                                        ", " + "; ".join(di["reasons"]) if di["reasons"] else ""),
                              "id": did(d), "data": di})
        for p in sl["punishments"]:
            if pid(p) not in pc.get("punishments", []):
                pi = p_item(p)
                items.append({"child": key, "type": "punishment", "date": pi["given"], "title": pi["nature"],
                              "content": clean("%s — %s — by %s%s" % (pi["given"], "; ".join(pi["reasons"]), pi["giver"],
                                                                     " — " + pi["homework"] if pi["homework"] else "")),
                              "id": pid(p), "data": pi})
    infos = fetch_informations(cl)
    prev_info = set((prev or {}).get("informations", []))
    cur["informations"] = [i["id"] for i in infos]
    for i in infos:
        if i["id"] not in prev_info:
            if not seeded_now:
                fill_info_content(cl, i)
                items.append({"child": info_child_label(i), "type": "information", "date": i["date"],
                              "title": i["title"] or "(no title)",
                              "content": ("From %s [%s]: " % (i["author"], i["category"])) + i["content"],
                              "id": i["id"], "data": pub_info(i)})
    discs = fetch_discussions(cl)
    prev_msg = set((prev or {}).get("messages", []))
    cur["messages"] = [m["id"] for d in discs for m in d["messages"]]
    if not seeded_now:
        for d in discs:
            new = [m for m in d["messages"] if m["id"] not in prev_msg and m["author"] is not None]
            if new:
                last = new[-1]
                items.append({"child": "all", "type": "discussion", "date": last["date"], "title": d["subject"],
                              "content": "From %s%s: %s" % (last["author"], " (+%d more)" % (len(new) - 1) if len(new) > 1 else "",
                                                          clean(last["content"])),
                              "id": last["id"], "data": {"discussion_id": d["id"], "new_messages": len(new), "unread": d["unread"]}})
    cur["last_run"] = t.isoformat()
    cur["seeded_at"] = (prev or {}).get("seeded_at") or t.isoformat()
    st.data["alerts"] = cur
    items.sort(key=lambda x: x["date"] or "", reverse=True)
    if seeded_now:
        items = []
    return {
        "mode": "alerts", "generated_at": t.isoformat(timespec="seconds"), "timezone": TZ_NAME,
        "seeded": seeded_now, "new_count": len(items), "items": items,
        "warnings": [],
    }


def mode_weekly(cl, args, st):
    t = now()
    today = t.date()
    end = today + dt.timedelta(days=7)
    warnings = []
    kids = child_list(cl, args.child)
    try:
        ag = fetch_agenda(cl, kids[0], today, end + dt.timedelta(days=60))
    except Exception as e:
        ag = []
        warnings.append("agenda unavailable: %s" % type(e).__name__)
    out = []
    for ch in kids:
        hw = fetch_homework(cl, ch, today, end)
        sl = fetch_school_life(cl, ch, today - dt.timedelta(days=14))
        lessons = fetch_lessons(cl, ch, today, end)
        tests = []
        for h in hw:
            if h["looks_like_test"]:
                tests.append({"source": "homework", "date": h["due"], "subject": h["subject"], "title": clean(h["description"], 160)})
        for e in sl["evaluations"]:
            if e.date and today <= d_of(e.date) <= end:
                tests.append({"source": "evaluations_list", "date": iso(e.date), "subject": subj(e), "title": e.name or "",
                              "description": e.description or ""})
        for l in lessons:
            if l["test"]:
                tests.append({"source": "timetable", "date": l["start"], "subject": l["subject"], "title": "Lesson flagged as test"})
        cag = agenda_for_child(ag, ch)
        events = [e for e in cag if not e["is_holiday"] and in_window(e, today, end)]
        for e in events:
            if e["looks_like_test"]:
                tests.append({"source": "agenda", "date": e["start"], "subject": None, "title": e["title"]})
        hol = [e for e in cag if e["is_holiday"]]
        hol_in = [e for e in hol if in_window(e, today, end)]
        upcoming = [e for e in hol if dt.datetime.fromisoformat(e["start"]).date() > end]
        out.append({
            "name": ch["name"], "first_name": ch["first_name"], "class": ch["class"],
            "homework": hw,
            "tests": sorted(tests, key=lambda x: (x["date"] or "", x["subject"] or "")),
            "timetable_changes": [l for l in lessons if l["canceled"] or l["changed"] or l["detention"]],
            "agenda_events": events, "holidays_in_window": hol_in,
            "next_holiday": upcoming[0] if upcoming else None,
        })
    return {"mode": "weekly", "generated_at": t.isoformat(timespec="seconds"), "timezone": TZ_NAME,
            "from": today.isoformat(), "to": end.isoformat(), "children": out, "warnings": warnings}


# ---------------------------------------------------------------- text rendering
def fdate(s):
    if not s:
        return "?"
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return s
    if ("T" in s or " " in s.strip()) and (d.hour or d.minute):
        return d.strftime("%a %d %b %H:%M")
    return d.strftime("%a %d %b")


def text_digest(r):
    L = ["# PRONOTE digest — %s" % r["date"], ""]
    for c in r["children"]:
        L += ["## %s (%s)" % (c["first_name"], c["class"])]
        L.append("**Homework today**")
        L += ["- [%s] %s: %s" % ("x" if h["done"] else " ", h["subject"], h["description"]) for h in c["homework_today"]] or ["- none"]
        L.append("**Homework due next (until %s)**" % fdate(c["homework_next_covers_until"]))
        L += ["- [%s] %s (%s): %s%s" % ("x" if h["done"] else " ", h["subject"], fdate(h["due"]), h["description"],
                                       " ⚠ test" if h["looks_like_test"] else "") for h in c["homework_next"]] or ["- none"]
        L.append("**Timetable today**")
        for l in c["timetable_today"]:
            flag = " ❌ CANCELED" if l["canceled"] else (" ⚠ %s" % l["status"] if l["changed"] else "")
            if l["test"]:
                flag += " 📝 test"
            L.append("- %s-%s %s%s (%s)" % (l["start"][11:], l["end"], l["subject"] or "?", flag, l["room"] or ""))
        if not c["timetable_today"]:
            L.append("- no lessons")
        L.append("**Recent grades**")
        L += ["- %s: %s/%s (class avg %s) %s%s — %s" % (g["subject"], g["grade"], g["out_of"], g["class_average"], fdate(g["date"]),
                                                       " 🆕" if g["new_since_last_digest"] else "", g["comment"]) for g in c["new_grades"]] or ["- none"]
        L.append("**Absences / delays / punishments (recent)**")
        rows = ["- Absence %s → %s (%s)%s" % (fdate(a["from"]), fdate(a["to"]), a["hours"],
                                              "" if a["justified"] else " — NOT justified") for a in c["absences"]]
        rows += ["- Delay %s %smin%s" % (fdate(d["date"]), d["minutes"], "" if d["justified"] else " — NOT justified") for d in c["delays"]]
        rows += ["- Punishment %s: %s — %s" % (fdate(p["given"]), p["nature"], "; ".join(p["reasons"])) for p in c["punishments"]]
        L += rows or ["- none"]
        L.append("")
    a = r["account"]
    L += ["## School-wide", "Unread: %d announcements, %d discussions" % (a["unread_informations"], a["unread_discussions"]), "",
          "**New announcements since %s**" % fdate(r["since"])]
    L += ["- [%s] %s (%s, %s): %s" % (info_child_label(i), i["title"], i["author"], fdate(i["date"]), i["content"]) for i in a["new_informations"]] or ["- none"]
    L.append("**New messages**")
    L += ["- %s — %s (%s): %s" % (m["discussion"], m["author"], fdate(m["date"]), m["content"]) for m in a["new_messages"]] or ["- none"]
    L.append("**Agenda next 7 days**")
    L += ["- %s %s%s" % (fdate(e["start"]), e["title"], " [%s]" % ", ".join(e["children"]) if e["children"] else "") for e in a["agenda_next_7_days"]] or ["- none"]
    for w in r["warnings"]:
        L.append("⚠ " + w)
    return "\n".join(L)


def text_weekly(r):
    L = ["# PRONOTE weekly planner — %s to %s" % (r["from"], r["to"]), ""]
    for c in r["children"]:
        L.append("## %s (%s)" % (c["first_name"], c["class"]))
        L.append("**Tests / evaluations**")
        L += ["- %s %s%s [%s]" % (fdate(x["date"]), x["subject"] + ": " if x["subject"] else "", x["title"], x["source"]) for x in c["tests"]] or ["- none detected"]
        L.append("**Homework**")
        L += ["- %s [%s] %s: %s%s" % (fdate(h["due"]), "x" if h["done"] else " ", h["subject"], h["description"],
                                     " ⚠ test" if h["looks_like_test"] else "") for h in c["homework"]] or ["- none"]
        L.append("**Timetable changes**")
        L += ["- %s %s %s" % (fdate(l["start"]), l["subject"], "CANCELED" if l["canceled"] else l["status"]) for l in c["timetable_changes"]] or ["- none"]
        L.append("**Agenda events**")
        L += ["- %s %s" % (fdate(e["start"]), e["title"]) for e in c["agenda_events"]] or ["- none"]
        L.append("**Holidays**")
        if c["holidays_in_window"]:
            L += ["- %s (%s → %s)" % (e["title"], fdate(e["start"]), fdate(e["end"])) for e in c["holidays_in_window"]]
        elif c["next_holiday"]:
            e = c["next_holiday"]
            L.append("- none this week; next: %s (%s → %s)" % (e["title"], fdate(e["start"]), fdate(e["end"])))
        else:
            L.append("- none")
        L.append("")
    for w in r["warnings"]:
        L.append("⚠ " + w)
    return "\n".join(L)


def text_alerts(r):
    if r["seeded"]:
        return "Alerts state seeded (no alerts on first run)."
    if not r["items"]:
        return "No new items."
    L = ["# %d new PRONOTE item(s)" % r["new_count"]]
    for i in r["items"]:
        L.append("- **[%s] %s** — %s (%s): %s" % (i["type"], i["child"], i["title"], fdate(i["date"]), i["content"]))
    return "\n".join(L)


# ---------------------------------------------------------------- main
class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        sys.exit(64)


def main():
    ap = Parser(description="Read-only PRONOTE parent reader (digest / alerts / weekly). "
                            "Exit codes: 0 ok, 2 login failed, 3 other error, 64 usage error.")
    ap.add_argument("mode", choices=["digest", "alerts", "weekly"])
    ap.add_argument("--text", action="store_true", help="markdown output instead of JSON")
    ap.add_argument("--no-save", action="store_true", help="do not update state.json (dry run)")
    ap.add_argument("--child", help="only this child (substring of name or class)")
    ap.add_argument("--days", type=int, default=2, help="look-back window in days for digest (default 2)")
    ap.add_argument("--max-items", type=int, default=15, help="max announcements/messages in digest")
    args = ap.parse_args()
    fn = {"digest": mode_digest, "alerts": mode_alerts, "weekly": mode_weekly}[args.mode]
    try:
        with State(save=not args.no_save) as st:
            def run(cl):
                st.data = _reload(st)  # retry starts from the unmodified on-disk state
                res = fn(cl, args, st)
                return res

            result = with_retry(run)
            if args.mode in ("digest", "alerts"):
                st.commit()
    except LoginError as e:
        sys.stderr.write("ERROR: login failed: %s\n" % e)
        return 2
    except Exception as e:
        sys.stderr.write("ERROR: %s: %s\n" % (type(e).__name__, str(e)[:300]))
        return 3
    if args.text:
        print({"digest": text_digest, "weekly": text_weekly, "alerts": text_alerts}[args.mode](result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _reload(st):
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


if __name__ == "__main__":
    sys.exit(main())
