# Security

Tandem can see your screen and, with *Computer use* on, control the mouse and keyboard.

Please report vulnerabilities privately, with "Report a vulnerability" on the repo's Security page, not in a public issue.

- **Models:** screenshots, speech and text go to the servers in your settings and nowhere else. A web search opens Google in your browser; with `search_url` set, your own search engine and the pages it finds are read too.
- **Acting:** computer use is off by default. Risky actions need your confirmation and are cancelled without an answer. Esc twice stops everything.
- **Files:** `~/Library/Application Support/Lookout` holds conversations and memory; `~/Library/Logs/Lookout` holds a week of logs. Keep both private.
- **Keys:** they are read from the files your settings name. They are never logged.
- **Local access:** the brain listens on `127.0.0.1` only and refuses connections from web pages.
