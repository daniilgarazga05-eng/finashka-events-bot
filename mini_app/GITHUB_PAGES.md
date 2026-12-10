# Static Mini App on GitHub Pages

GitHub Pages serves the files in this folder as a static site. It does not run
the Telegram bot or the Python API. The page reads `events.json`; in-app
registration and personal registration lists are unavailable. Existing
organizer and registration links continue to open normally.

## Update the event list

With a current `events.sqlite3` database, run from the project root:

```powershell
.\.venv\Scripts\python.exe mini_app\export_static_events.py
```

Commit and push the updated `mini_app/events.json` (and any new poster files) to
`main`. The GitHub Actions workflow publishes the site automatically.

In the repository settings, set **Pages → Build and deployment → Source** to
**GitHub Actions**. The project site URL is:

```text
https://daniilgarazga05-eng.github.io/finashka-events-bot/
```

Use that HTTPS URL as the Telegram Mini App URL in BotFather. The bot itself can
remain stopped; GitHub Pages serves the static Mini App independently.
