"""One-off: print each office's full time grid (free + taken) for the watched days."""
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, "watcher")
import watch as w

for name, cid in w.CFG["offices"].items():
    o = w.Office(name, cid)
    try:
        html = o.calendar()
    except Exception as e:
        print(f"{name}: could not open calendar ({e})")
        continue
    for d in w.TARGETS:
        iso = datetime(d.year, d.month, d.day, tzinfo=w.BERLIN).astimezone(timezone.utc)
        try:
            _, res = o.req("/Appointment/SetDate",
                           {"date": iso.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                            "__RequestVerificationToken": w.token_after(html, 'id="__AntiForgeryForm"')},
                           {"X-Requested-With": "XMLHttpRequest"})
        except Exception as e:
            print(f"{name} {w.fmt(d)}: error {e}")
            continue
        btns = re.findall(r'(<button[^>]*name="time"[^>]*>)\s*(\d{1,2}:\d{2})\s*</button>', res)
        times = [t for _, t in btns]
        free = [t for tag, t in btns if "disabled" not in tag]
        span = f"{times[0]}-{times[-1]}" if times else "none"
        print(f"{name} {w.fmt(d)}: {len(times)} slots, {span} | all: {' '.join(times)} | free now: {free}")
        if not btns:
            print("   raw:", re.sub(r"\s+", " ", res)[:400])
