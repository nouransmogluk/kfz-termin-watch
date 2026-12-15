# kfz-termin-watch

Watches the Landkreis Ludwigsburg Kfz-Zulassung booking calendar
(service "Abgabe der Zulassungsunterlagen") at Ludwigsburg, Besigheim,
Gerlingen and Vaihingen, every ~2 minutes, for the dates in
[`watcher/config.json`](watcher/config.json).

When one of those dates has a free slot, the watcher opens an issue that
@mentions the owner, so GitHub sends an email. The issue closes itself when
the day is booked out again.

- **Change dates or offices:** edit `watcher/config.json` on GitHub.
- **Stop it:** Actions tab → *watch* → ⋯ → *Disable workflow*. It also
  switches itself off after the last date in the config.
