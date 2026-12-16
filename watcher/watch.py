"""
Kfz-Termin watcher for the Landkreis Ludwigsburg booking site (termine.crossing.de).

For each office it walks the booking flow once (service "Abgabe der
Zulassungsunterlagen" -> office -> calendar), then re-reads the calendar every
~2 minutes. The calendar page lists booked-out days in `disabledDates`; any
target date that is bookable and not in that list has a free slot.

When a target date frees up it opens a GitHub issue that @mentions you, so
GitHub emails you. When the day is booked out again the issue is closed.
Only Python's standard library is used.
"""
import http.cookiejar
import json
import os
import random
import re
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
BASE = "https://termine.crossing.de/319833962"
BOOK_URL = BASE + "/Appointment/Index/1"
BERLIN = ZoneInfo("Europe/Berlin")
UA = ("Mozilla/5.0 (Linux; Android 15; Pixel 8 Pro) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")
TARGETS = sorted(date.fromisoformat(d) for d in CFG["target_dates"])
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
EARLIEST = CFG.get("earliest_times", {})  # per date: only slots at/after this time count
LATEST = CFG.get("latest_times", {})      # per date: only slots before this time count
PREFIX = "Frei:"
PROBLEM_TITLE = "Watcher problem"
BOT = "github-actions[bot]"
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
ALERT_EMAIL = os.environ.get("ALERT_EMAIL", "").strip()  # GitHub secret, never printed
REPO = os.environ.get("REPO", "")
FAIL_LIMIT = 8  # consecutive failed checks of one office before opening a problem issue


def fmt(d):
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m.}"


def token_after(html, marker):
    """Anti-forgery token of the first hidden token input after `marker`."""
    i = html.find(marker)
    m = re.search(r'<input[^>]*name="__RequestVerificationToken"[^>]*value="([^"]+)"', html[max(i, 0):])
    if not m:
        raise RuntimeError(f"no anti-forgery token after {marker!r}")
    return m.group(1)


def parse_calendar(html):
    """Returns (set of booked-out dates, last bookable date)."""
    arr = re.search(r"disabledDates\s*=\s*new Array\((.*?)\)\s*;", html, re.S)
    mx = re.search(r"maxDate\s*=\s*(\d+)", html)
    if not arr or not mx:
        raise RuntimeError("calendar data not found on page")
    disabled = {datetime.fromtimestamp(int(x) / 1000, BERLIN).date()
                for x in re.findall(r"new Date\((\d+)\)", arr.group(1))}
    return disabled, datetime.fromtimestamp(int(mx.group(1)) / 1000, BERLIN).date()


def free_targets(html, today):
    disabled, last = parse_calendar(html)
    return [d for d in TARGETS if today <= d <= last and d.weekday() < 5 and d not in disabled]


def parse_times(html):
    return [t for tag, t in re.findall(r'(<button[^>]*name="time"[^>]*>)\s*(\d{1,2}:\d{2})\s*</button>', html)
            if "disabled" not in tag]


class Office:
    def __init__(self, name, cid):
        self.name, self.cid = name, str(cid)
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.ready = False
        self.fails = 0
        self.last_error = ""
        self.ok_this_cycle = False

    def req(self, path, data=None, headers=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        h = {"User-Agent": UA, "Accept-Language": "de-DE,de;q=0.9"}
        h.update(headers or {})
        with self.opener.open(urllib.request.Request(BASE + path, data=body, headers=h), timeout=30) as r:
            return r.geturl(), r.read().decode("utf-8", "replace")

    def start(self):
        """Walk the booking flow: service -> office -> calendar."""
        self.jar.clear()
        _, html = self.req("/Appointment/Index/1")
        tok = token_after(html, 'id="form-add-concern-items"')
        _, res = self.req("/Appointment/ChangeSelection", {"concernID": CFG["concern_id"], "count": 1},
                          {"__RequestVerificationToken": tok, "X-Requested-With": "XMLHttpRequest"})
        if CFG["concern_id"] not in json.loads(res).get("selectedConcernIDs", []):
            raise RuntimeError("service selection was not accepted")
        _, html = self.req("/Appointment/SelectLocation")
        tok = token_after(html, 'action="/319833962/Appointment/SelectLocation"')
        url, html = self.req("/Appointment/SelectLocation",
                             {"customerID": self.cid, "__RequestVerificationToken": tok})
        if "disabledDates" not in html:
            raise RuntimeError(f"no calendar after choosing the office (landed on {url})")
        self.ready = True
        return html

    def calendar(self):
        if self.ready:
            _, html = self.req("/Appointment/SelectDateAndTime")
            if "disabledDates" in html:
                return html
        return self.start()  # first run, or the session expired

    def free_times(self, d, calendar_html):
        """Free time slots on day d (best effort, for the alert text)."""
        try:
            iso = datetime(d.year, d.month, d.day, tzinfo=BERLIN).astimezone(timezone.utc)
            _, html = self.req("/Appointment/SetDate",
                               {"date": iso.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                "__RequestVerificationToken": token_after(calendar_html, 'id="__AntiForgeryForm"')},
                               {"X-Requested-With": "XMLHttpRequest"})
            return parse_times(html)
        except Exception as e:
            print(f"  (could not read times for {self.name} {d}: {e})", flush=True)
            return None


# ---------------------------------------------------------------- email (FormSubmit)
def send_email(subject, text):
    """Emails ALERT_EMAIL via formsubmit.co (no account needed; the first send asks
    the recipient to tap "Activate" once). Returns True if FormSubmit accepted it."""
    if not ALERT_EMAIL:
        return False
    req = urllib.request.Request(
        "https://formsubmit.co/ajax/" + urllib.parse.quote(ALERT_EMAIL), method="POST",
        data=json.dumps({"_subject": subject, "message": text, "_template": "box",
                         "_captcha": "false"}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA,
                 "Origin": "https://github.com", "Referer": f"https://github.com/{REPO}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read() or b"{}")
    except Exception as e:
        print(f"  (email not sent: {type(e).__name__})", flush=True)
        return False
    ok = str(res.get("success")).lower() == "true"
    print(f"  email {'sent' if ok else 'NOT sent'}: {subject} ({res.get('message', '')[:160]})", flush=True)
    return ok


# ---------------------------------------------------------------- GitHub issues
def gh(method, path, payload=None):
    req = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "kfz-termin-watch"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def open_bot_issues():
    items = gh("GET", f"/repos/{REPO}/issues?state=open&per_page=100") or []
    return {i["title"]: i for i in items if "pull_request" not in i and i["user"]["login"] == BOT}


def create_issue(title, body):
    i = gh("POST", f"/repos/{REPO}/issues", {"title": title, "body": body})
    print(f"  -> opened issue #{i['number']}: {title}", flush=True)


def close_issue(issue, comment):
    gh("POST", f"/repos/{REPO}/issues/{issue['number']}/comments", {"body": comment})
    gh("PATCH", f"/repos/{REPO}/issues/{issue['number']}", {"state": "closed"})
    print(f"  -> closed issue #{issue['number']}: {issue['title']}", flush=True)


def alert_text(office, d, times, now):
    if times:
        slots = ", ".join(times)
    elif times == []:
        slots = "none listed any more (may already be gone)"
    else:
        slots = "couldn't read them, check the site"
    return (f"Free slot: {office}, {fmt(d)}{d.year}\n\n"
            f"Free times (as of {now:%H:%M}): {slots}\n\n"
            f"Book now: {BOOK_URL}\n"
            f"Tap + at 'Abgabe der Zulassungsunterlagen (auch Ummeldung)' -> 'Standort auswählen' "
            f"-> {office} -> 'Weiter zur Datumsauswahl' -> {d:%d.%m.}\n\n"
            f"You'll get a second email once it's gone again.")


def notify(subject, text):
    """Email first; if that fails, @mention the owner in the issue so GitHub emails them."""
    return "" if send_email(subject, text) else f"@{CFG['notify_user']} "


def sync_issues(offices, found, now):
    if not (GH_TOKEN and REPO):
        print("  (no GitHub token: not opening issues)", flush=True)
        return
    issues = open_bot_issues()
    by_name = {o.name: o for o in offices}
    for title, (o, d, html, times) in found.items():
        if title not in issues:
            text = alert_text(o.name, d, times, now)
            create_issue(title, notify(title, text) + text)
    for title, issue in issues.items():
        if title.startswith(PREFIX) and title not in found:
            office = by_name.get(title.split()[1])
            if office and office.ok_this_cycle:  # never close because of a failed check
                msg = f"Gone again (checked {now:%d.%m. %H:%M})."
                send_email("Weg: " + title[len(PREFIX):].strip(), msg)
                close_issue(issue, msg)
    broken = [o for o in offices if o.fails >= FAIL_LIMIT]
    if broken and PROBLEM_TITLE not in issues:
        details = "\n".join(f"- {o.name}: {o.last_error}" for o in broken)
        text = f"The Kfz watcher can't read the calendar right now; it keeps retrying.\n\n{details}"
        create_issue(PROBLEM_TITLE, notify("Kfz watcher problem", text) + text)
    elif not broken and PROBLEM_TITLE in issues and all(o.ok_this_cycle for o in offices):
        close_issue(issues[PROBLEM_TITLE], "Working again.")


# ---------------------------------------------------------------- main loop
def paused(now):
    """True while before config pause_until (Berlin time); no requests to the site then."""
    until = CFG.get("pause_until")
    return bool(until) and now < datetime.fromisoformat(until).replace(tzinfo=BERLIN)


def cycle(offices):
    now = datetime.now(BERLIN)
    if paused(now):
        print(f"[{now:%d.%m. %H:%M:%S}] paused until {CFG['pause_until']}", flush=True)
        return
    found, status = {}, []
    for o in offices:
        o.ok_this_cycle = False
        try:
            html = o.calendar()
            days = []
            for d in free_targets(html, now.date()):
                times = o.free_times(d, html)
                start = EARLIEST.get(d.isoformat(), "00:00")
                end = LATEST.get(d.isoformat(), "24:00")
                fitting = None if times is None else [t for t in times if start <= t.zfill(5) < end]
                if fitting is None or fitting:  # alert if a slot fits the window (or times unreadable)
                    days.append(d)
                    found[f"{PREFIX} {o.name} {fmt(d)}"] = (o, d, html, fitting)
            o.fails, o.ok_this_cycle = 0, True
            status.append(f"{o.name}: " + ("FREE " + ", ".join(fmt(d) for d in days) if days else "full"))
        except Exception as e:
            o.fails += 1
            o.ready = False
            o.last_error = f"{type(e).__name__}: {e}"[:300]
            status.append(f"{o.name}: error #{o.fails} ({o.last_error[:100]})")
        time.sleep(random.uniform(1, 3))
    print(f"[{now:%d.%m. %H:%M:%S}] " + " | ".join(status), flush=True)
    try:
        sync_issues(offices, found, now)
    except Exception as e:
        print(f"  (GitHub API error: {e})", flush=True)


def finished(today):
    """After the last target date: switch the workflow off and stop the run chain."""
    if today <= TARGETS[-1]:
        return False
    print("All target dates have passed - switching the watcher off.", flush=True)
    open(os.path.join(HERE, ".done"), "w").close()
    if GH_TOKEN and REPO:
        try:
            gh("PUT", f"/repos/{REPO}/actions/workflows/watch.yml/disable")
        except Exception as e:
            print(f"  (could not disable workflow: {e})", flush=True)
    return True


def main():
    if finished(datetime.now(BERLIN).date()):
        return
    if os.environ.get("TEST_ALERT") == "true":
        if not ALERT_EMAIL:
            print("TEST: no ALERT_EMAIL secret set - alerts fall back to GitHub @mentions", flush=True)
        send_email("Kfz watcher: test alert",
                   "If you can read this, slot alerts for Ludwigsburg, Besigheim and Gerlingen "
                   "will reach this inbox.")
    offices = [Office(n, c) for n, c in CFG["offices"].items()]
    run_until = time.time() + float(os.environ.get("RUN_MINUTES") or 0) * 60
    while True:
        cycle(offices)
        if time.time() > run_until:
            break
        time.sleep(max(30, CFG["interval_seconds"] + random.uniform(-20, 20)))


if __name__ == "__main__":
    main()
