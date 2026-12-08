# pronote-parent-skill

A **read-only** command-line reader for a **PRONOTE parent account**, plus an agent skill (`SKILL.md`) that tells an
AI assistant how to use it to send parents a daily digest, alerts for new items, and a weekly homework/test planner.

Built on [pronotepy](https://github.com/bain3/pronotepy) (pinned to a GitHub `main` commit known to work with
PRONOTE 2026). Tested against PRONOTE 2026.2.9.

> PRONOTE is a product of Index Éducation. This project is independent and not affiliated with or endorsed by
> Index Éducation.

## What it does

Children linked to the parent account are **discovered automatically**. Three modes:

| Mode | Purpose |
|---|---|
| `digest` | Morning overview: homework due today / next school day, today's timetable and changes, recent grades, absences, delays and punishments, new school announcements and teacher messages since the last digest, agenda for the next 7 days. |
| `alerts` | Only what is **new** since the previous alerts run: grades, absences, delays, punishments, announcements, messages. The first run only seeds the state and reports nothing. |
| `weekly` | Next 7 days per child: homework, tests/evaluations, timetable changes, agenda events, holidays. |

Output is JSON by default, or markdown with `--text`.

## Privacy and security

- **Read-only.** The script only sends read requests. It never submits, replies, sends messages, justifies absences,
  or changes anything. Announcement and discussion reads were checked not to change the unread state in PRONOTE.
- **Credentials** live in `credentials.json` (or environment variables). Keep the file private: `chmod 600 credentials.json`.
  It is listed in `.gitignore`. If an AI assistant sets it up for you, give it your login through the assistant's
  secure credential form, not in the chat.
- **State** (`state.json`, chmod 600) stores only content fingerprints (short SHA-1 hashes of subject/date/text) of items
  already seen, so "new" can be detected. PRONOTE object ids change on every login, which is why content is hashed instead.
- Output contains your children's names, grades and school messages. Treat it like any school document.
- Nothing is sent anywhere except to your school's PRONOTE server.

## Quick start

Requires Python 3.9+ on Linux or macOS (on Windows use WSL; the script uses `fcntl` file locks).

```bash
git clone <this repository> pronote-parent-skill
cd pronote-parent-skill
python3 -m venv venv
venv/bin/pip install -r requirements.txt      # includes pronotepy @ git+...@34e1486d0cef3517cf73cf66ecfdcd585ebcac91

cp credentials.example.json credentials.json
chmod 600 credentials.json
# edit credentials.json: your PRONOTE *parent* URL, username, password, optional timezone

./run.sh digest --text --no-save              # dry-run test
```

`run.sh` simply calls `venv/bin/python pronote.py` from the folder it lives in.

## Configuration

`credentials.json` (next to the script, or wherever `PRONOTE_CRED_FILE` points):

```json
{
  "url": "https://<school-id>.index-education.net/pronote/parent.html",
  "username": "PARENT_USERNAME",
  "password": "PARENT_PASSWORD",
  "timezone": "Europe/Paris"
}
```

| Variable | Meaning |
|---|---|
| `PRONOTE_URL` | PRONOTE parent page URL (must end in `parent.html`) |
| `PRONOTE_USERNAME` | Parent username |
| `PRONOTE_PASSWORD` | Parent password |
| `PRONOTE_TZ` | Optional IANA timezone used for "today" (default: the machine's local timezone) |
| `PRONOTE_CRED_FILE` | Path to the credentials file (default `./credentials.json`) |
| `PRONOTE_STATE` | Path to the state file (default `./state.json`) |

Environment variables override the file.

## Usage

```
./run.sh {digest|alerts|weekly} [--text] [--no-save] [--child NAME] [--days N] [--max-items N]
```

- `--text` — markdown instead of JSON.
- `--no-save` — dry run: the state file is read but not updated, and nothing is written.
- `--child NAME` — only children whose name or class contains NAME (case/accent-insensitive).
- `--days N` — digest look-back window for recent grades/absences (default 2).
- `--max-items N` — max announcements/messages listed in the digest (default 15).

Exit codes: **0** ok · **2** login failed (check/re-enter credentials) · **3** other error (after one automatic
re-login retry) · **64** usage error. Errors go to stderr.

`digest` and `alerts` keep **separate** state (`digest` and `alerts` keys in `state.json`), so running one does not
hide items from the other.

## Sample outputs

All names and content below are **made up** for illustration.

### `./run.sh digest --text`

```markdown
# PRONOTE digest — 2026-03-10

## Alex (5B)
**Homework today**
- [ ] MATHÉMATIQUES: Exercices 12 et 13 page 84
- [x] ANGLAIS LV1: Learn the vocabulary list
**Homework due next (until Wed 11 Mar)**
- [ ] SVT: Préparer l'évaluation sur la cellule ⚠ test
**Timetable today**
- 08:00-08:55 FRANÇAIS (B12)
- 08:55-09:50 HISTOIRE-GÉOGRAPHIE ❌ CANCELED (B14)
**Recent grades**
- MATHÉMATIQUES: 15/20 (class avg 12.4) Mon 09 Mar 🆕 — Fractions
**Absences / delays / punishments (recent)**
- Absence Mon 09 Mar 08:00 → Mon 09 Mar 09:50 (1h50) — NOT justified

## Sam (CM1 A)
**Homework today**
- none
...

## School-wide
Unread: 3 announcements, 1 discussions

**New announcements since Mon 09 Mar**
- [all] Sortie scolaire de printemps (Vie scolaire, Mon 09 Mar): Inscription avant le 20 mars.
**New messages**
- Réunion parents-professeurs — Mme Exemple (Mon 09 Mar): Bonjour, la réunion aura lieu jeudi...
**Agenda next 7 days**
- Thu 12 Mar Conseil de classe 5B [Alex Exemple]
```

### `./run.sh alerts --text`

```markdown
# 2 new PRONOTE item(s)
- **[grade] EXEMPLE Alex** — MATHÉMATIQUES (Mon 09 Mar): 15/20 (class avg 12.4) — Fractions
- **[absence] EXEMPLE Alex** — Absence (1h50) (Mon 09 Mar 08:00): Mon 09 Mar 08:00 → Mon 09 Mar 09:50, NOT justified
```

When nothing is new: `No new items.` On the first run: `Alerts state seeded (no alerts on first run).`

### `./run.sh weekly --text`

```markdown
# PRONOTE weekly planner — 2026-03-08 to 2026-03-15

## Alex (5B)
**Tests / evaluations**
- Wed 11 Mar SVT: Évaluation sur la cellule [homework]
**Homework**
- Tue 10 Mar [ ] MATHÉMATIQUES: Exercices 12 et 13 page 84
- Wed 11 Mar [ ] SVT: Préparer l'évaluation sur la cellule ⚠ test
**Timetable changes**
- Tue 10 Mar 08:55 HISTOIRE-GÉOGRAPHIE CANCELED
**Agenda events**
- Thu 12 Mar Conseil de classe 5B
**Holidays**
- none this week; next: Vacances de printemps (Sat 11 Apr → Mon 27 Apr)
```

### JSON shape (digest, abbreviated)

```json
{
  "mode": "digest", "generated_at": "...", "timezone": "Europe/Paris", "date": "2026-03-10",
  "first_digest": false, "since": "...",
  "children": [{
    "name": "EXEMPLE Alex", "first_name": "Alex", "class": "5B",
    "homework_today": [{"id": "...", "subject": "...", "due": "...", "description": "...", "done": false, "looks_like_test": false}],
    "homework_next": [], "homework_next_covers_until": "2026-03-11",
    "timetable_today": [{"subject": "...", "start": "2026-03-10 08:00", "end": "08:55", "canceled": false, "status": null, "changed": false, "test": false}],
    "timetable_alerts": [], "new_grades": [{"subject": "...", "grade": "15", "out_of": "20", "class_average": "12,4", "date": "2026-03-09", "new_since_last_digest": true}],
    "absences": [], "delays": [], "punishments": []
  }],
  "account": {"unread_informations": 3, "unread_discussions": 1, "new_informations": [], "new_messages": [], "agenda_next_7_days": []},
  "warnings": []
}
```

`alerts` JSON: `{"mode": "alerts", "seeded": false, "new_count": 2, "items": [{"child", "type", "date", "title", "content", "id", "data"}]}`.
`weekly` JSON: `{"mode": "weekly", "from", "to", "children": [{"homework", "tests", "timetable_changes", "agenda_events", "holidays_in_window", "next_holiday"}]}`.

## Using it with an AI assistant

`SKILL.md` is an agent-skill file: copy this folder where your assistant loads skills, and it will follow the setup,
run the modes, write friendly summaries, and respect the read-only rule. Suggested schedules: weekday 06:00 digest,
hourly 07:00–20:00 alerts (silent when nothing is new), Sunday 18:00 weekly planner.

## How it works (technical notes)

- Uses pronotepy's `ParentClient` for homework, timetable, grades, absences, delays, punishments, evaluations and discussions.
- The **agenda** tab is not exposed by pronotepy; it is read with a raw **read-only** `PageAgenda` request.
- Announcements ("Informations et sondages") are listed with a raw read-only `PageActualites` request, and their body
  with a detail request format that works on PRONOTE 2026.2.9.
- Grading periods: PRONOTE lists trimesters/semesters and often a whole-year period. The whole-year period is skipped
  (by name, e.g. "Année"/"Año", or when it is much longer than the others) so items are not fetched twice; results are
  deduplicated by fingerprint anyway.

## Limitations

- **Grade date is the test date**, not the day the grade was entered in PRONOTE. "Recent grades" in the digest therefore
  uses a look-back window (`--days`) plus fingerprint comparison with the previous digest.
- **Test/evaluation detection is heuristic**: it looks for words like *évaluation, contrôle, test, examen, DS, prueba,
  evaluación, examen, quiz* in homework, agenda titles and the timetable's test flag. It can miss tests or flag
  non-tests.
- Holiday detection in the agenda is also keyword-based (French/Spanish/English words).
- **ENT / SSO logins** (schools where you sign in through a regional or school ENT portal) are **not
  supported**, unless the pinned pronotepy supports that particular portal. Direct PRONOTE username/password is required.
- Only parent accounts (`parent.html`) are supported.
- PRONOTE is proprietary and changes; a future PRONOTE release may break the raw requests. `warnings` in the output
  reports partial failures such as "agenda unavailable".
- Attachments are not downloaded; the output only says whether an announcement has attachments.

## Languages

PRONOTE is used in French schools and in French schools abroad, including Spanish-speaking countries. The tool handles
French and Spanish content: subject names and homework are passed through unchanged, keyword detection for tests and
holidays covers French, Spanish and English, and child matching ignores accents. The `--text` labels are in English;
an AI assistant can present the result in the parent's language.

## License

[MIT](LICENSE) © PRONOTE Parent Skill contributors.
