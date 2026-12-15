# kfz-termin-watch

Watches the Landkreis Ludwigsburg Kfz-Zulassung booking calendar
(service "Abgabe der Zulassungsunterlagen") at Ludwigsburg, Besigheim,
and Gerlingen, every ~2 minutes, for the dates in
[`watcher/config.json`](watcher/config.json).

When one of those dates has a free slot, the watcher emails the address in
the `ALERT_EMAIL` repository secret (sent through formsubmit.co) and opens an
issue as a record. If the email can't be sent, the issue @mentions the owner
instead, so GitHub emails them. The issue closes itself when the day is booked
out again.

- **Change dates or offices:** edit `watcher/config.json` on GitHub.
- **Stop it:** Actions tab → *watch* → ⋯ → *Disable workflow*. It also
  switches itself off after the last date in the config.
