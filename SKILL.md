---
name: pronote-parent
description: Use when a parent wants to check their children's PRONOTE parent account (homework, grades, timetable, absences, delays, punishments, school announcements, teacher messages, agenda), or wants a daily digest, alerts for new items, or a weekly homework/test planner from PRONOTE.
---

# PRONOTE Parent Skill

Read-only access to a **PRONOTE parent account** through `pronote.py` (built on [pronotepy](https://github.com/bain3/pronotepy)).
It produces structured JSON (or markdown with `--text`) that you turn into a friendly summary for the parent.
Children are discovered automatically from the account, so it works for one child or several.

## Strict rules

1. **Read-only.** Never submit, reply to, send, justify, mark as read, acknowledge, or change anything in PRONOTE.
   The script only issues read requests. Do not add write features, and never use the browser to "complete" an action
   (e.g. justifying an absence) on the parent's behalf. If the parent wants to act, tell them to do it in PRONOTE themselves.
2. **Credentials never go in chat.** Never ask the parent to type or paste their PRONOTE password (or username) into the
   conversation. Use your secure credential mechanism (a secure input form / secret store). Never print, echo, log,
   or include credentials in summaries, files you share, or error reports.
3. **Keep private data private.** Output contains children's names, grades and school messages. Only show it to the parent
   (or whoever they designated). Do not post it to shared channels unless the parent asked for that.

## First-time setup

1. **Install** (Python 3.9+; Linux/macOS, or WSL on Windows because the script uses `fcntl` locks):
   ```bash
   cd <this skill folder>
   python3 -m venv venv
   venv/bin/pip install -r requirements.txt   # pinned pronotepy commit known to work with PRONOTE 2026
   ```
2. **Ask for the login securely.** Ask the parent for three things through your secure credential mechanism:
   - the PRONOTE **parent** URL, e.g. `https://<school-id>.index-education.net/pronote/parent.html`
     (it must be the `parent.html` page, not the student or teacher page);
   - the PRONOTE username;
   - the PRONOTE password.
   Optionally the IANA timezone of the school (e.g. `Europe/Paris`, `America/Mexico_City`) if the machine running the
   script is in another timezone.
3. **Store the credentials file** with restricted permissions:
   ```bash
   cp credentials.example.json credentials.json && chmod 600 credentials.json
   # then fill url / username / password (/ timezone) using the values from the secure store, without displaying them
   ```
   Alternatively export `PRONOTE_URL`, `PRONOTE_USERNAME`, `PRONOTE_PASSWORD` (and optional `PRONOTE_TZ`) from the
   secret store at run time; environment variables override the file. `PRONOTE_CRED_FILE` and `PRONOTE_STATE` move the
   credentials and state files elsewhere.
4. **Test** with a dry run:
   ```bash
   ./run.sh digest --no-save --text
   ```
   Check that every child appears with the right class. Exit code 0 = OK.

## Running the modes

| Mode | Command | What it returns | State |
|---|---|---|---|
| Daily digest | `./run.sh digest [--text] [--days 2] [--child NAME]` | Per child: homework due today and next (through Monday if tomorrow is a weekend), today's timetable and changes, recent grades (flagged `new_since_last_digest`), recent absences/delays/punishments. Account-wide: new announcements and teacher messages since the last digest, unread counts, agenda for the next 7 days. | Remembers what the digest already showed (`digest` key) |
| Alerts | `./run.sh alerts [--text] [--child NAME]` | Only items that are **new since the previous alerts run**: grades, absences, delays, punishments, announcements, teacher messages. | Compares content fingerprints (`alerts` key). The **first run seeds** the state and reports nothing (`"seeded": true`). |
| Weekly planner | `./run.sh weekly [--text] [--child NAME]` | Per child, next 7 days: homework, tests/evaluations, timetable changes, agenda events, holidays this week or the next holiday. | None |

Common options: `--text` (markdown instead of JSON), `--no-save` (dry run: read the state but do not update it and
write nothing), `--child NAME` (substring of a child's name or class), `--days N` (digest look-back window, default 2).

**Exit codes:** `0` success · `2` login failed · `3` other error (network, PRONOTE change; one automatic re-login retry
already happened) · `64` usage error. Errors are written to stderr as `ERROR: ...`.

## Turning output into something friendly

Use JSON when you need to reason about fields; `--text` is fine for a quick read. Write in the parent's language.

**Daily digest** (one short section per child, then school-wide):
- Order: what is due today (mark ☐ not done / ☑ done from `done`), homework coming up, timetable changes
  (canceled / replaced lessons), new or recent grades (say "new" when `new_since_last_digest` is true),
  absences/delays not justified (highlight them: they usually need a parent's justification in PRONOTE — just mention it,
  don't do it), punishments.
- School-wide: new announcements and messages (title, sender, one-line summary), upcoming agenda events.
- Skip empty sections or say "nothing new" in one line. Keep it scannable; put urgent items (tests, unjustified absences) first.
- On the very first digest (`first_digest: true`) "new" flags are based on dates only; mention that briefly if useful.

**Alerts:**
- If `seeded` is true or `new_count` is 0 → **stay silent**: send nothing.
- Otherwise send one compact message listing each item: type (grade / absence / delay / punishment / announcement /
  message), child, date, and the short `content`. Group by child.

**Weekly planner:**
- Per child, day by day for the next 7 days: tests/evaluations (from `tests`, with their `source`), homework due,
  canceled/changed lessons, agenda events (class councils, outings...), holidays.
- End with a short "prepare this week" list (e.g. materials to bring, revision for tests).

## Suggested schedules

Create scheduled routines (in the parent's timezone) if the parent wants automation:

| Routine | When | Command | Delivery |
|---|---|---|---|
| Daily digest | Weekdays 06:00 | `./run.sh digest` | Always send the digest |
| Alerts | Hourly, 07:00–20:00 every day | `./run.sh alerts` | Send only if `new_count > 0` (silent otherwise) |
| Weekly planner | Sunday 18:00 | `./run.sh weekly` | Always send the planner |

Do not run two modes that write state at the same moment on purpose; the script serializes state writes with a lock,
but spacing them a minute apart keeps logs clean.

## Error handling

- **Exit 2 (login failed):** the credentials are wrong, were changed, or the school's login flow changed. Tell the parent
  and **re-ask for the login through the secure credential mechanism** (never in chat). Update the credentials file
  (chmod 600). Do not retry in a loop: repeated failed logins can lock the account. If the parent signs in through an
  ENT / SSO portal, direct username/password login may not be supported (see README limitations).
- **Exit 3 (other error):** read the stderr message. Network errors: retry later (next scheduled run). If it persists,
  PRONOTE may have changed; check whether a newer pronotepy fixes it, and tell the parent what failed. If only the agenda
  failed, the output still arrives with a `warnings` entry ("agenda unavailable").
- **Exit 64:** the command line was wrong; check the mode and options with `./run.sh --help`.
- Never include credentials in error messages you relay.

## Files

- `pronote.py` — the reader. `run.sh` — runs it with the local `venv`.
- `credentials.json` — private, chmod 600, never commit or share. `state.json` — fingerprints of seen items, chmod 600.
- `README.md` — human documentation, output schema, limitations.
