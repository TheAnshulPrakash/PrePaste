

![PrePaste](images/prepaste_banner.png)

**A fast, local clipboard scanner that catches API keys, tokens and personal data before they end up in an AI chat, an email or a public repo.**

🌐 **Website: [prepaste.github.io](https://prepaste.github.io)** · [Quick start](#quick-start) · [Customizing](#customizing)

![Demo](images/prepaste_banner_md.png)

PrePaste runs in the background and scans whatever you copy. If it finds a secret or personal data, a small notification pops up and offers a one-click redaction. If nothing is wrong, it stays out of your way.

It works on Windows, macOS and Linux, and everything runs on your machine for full privacy.

## Why it exists

AI assistants are now part of everyday work, and the stuff people hand them is often a config file, a stack trace with a token in it, or a customer email. Most leaks aren't careless, they're just fast. PrePaste checks the clipboard so you don't have to read every line yourself.

## How it works

PrePaste uses two detection layers so it can be both quick and thorough:

- **Regex for credentials.** Patterns for API keys, GitHub tokens, AWS keys, JWTs, bearer tokens, connection strings and private keys. This is the fast path, so a scan finishes almost instantly.
- **Microsoft Presidio for PII.** Names, emails, phone numbers, credit cards, IP addresses, organizations, locations and national IDs, powered by spaCy.

The notification overlay is built on **PyQt6**, which keeps it responsive and lightweight. The settings app and the viewer are built with **Flet**, so the interface is easy to read, tweak and extend.

```text
Clipboard → Monitor → Detection ─┬─ Regex (secrets)
                                 └─ Presidio (PII)
                                        │
                                  Notification (PyQt6)
                                   ┌────┴────┐
                                Ignore    Redact
                                            │
                                   History → Diff viewer
```

![Notification](images/notification.png)

## Features

- **Instant notifications** through a lightweight PyQt6 overlay
- **One-click redaction** that keeps the surrounding text, so it's still useful to paste
- **Diff viewer** showing original vs. redacted text, with changed lines highlighted
- **Local history** of redactions (optional, stored on your disk only)
- **Per-detector control**: turn any detector on or off
- **Cross-platform**: Windows, macOS and Linux

![Diff viewer](images/diff-viewer.png)

## What it detects

| Layer | Examples |
|---|---|
| Regex | API keys, GitHub personal access tokens, AWS credentials, JWTs, bearer tokens, database connection strings, private keys, generic secrets |
| Presidio | Person names, emails, phone numbers, credit cards, IP addresses, organizations, locations, national identifiers, other supported Presidio entities |

![Detection example](images/detection-example.png)

> Credential matching is pattern-based. A hit means "this looks like a secret", not "this is a valid one", so expect the occasional false positive.

## Customizing

PrePaste is meant to be bent to your workflow. From the settings app you can change:

- Which PII and credential detectors are active
- Detection confidence threshold
- The spaCy language model
- Notification behavior and clipboard actions
- History on/off and retention

Because the UI is written in Flet and the secret patterns are plain regex, adding your own rules or changing how the app looks doesn't take a deep dive into the codebase.

![Settings](images/settings.png)

## Quick start

```bash
git clone https://github.com/TheAnshulPrakash/PrePaste.git
cd PrePaste

python -m pip install -r requirements.txt
python -m spacy download en_core_web_lg

flet run notif.py
```

Prefer a ready-made build? Download the [Windows version](https://drive.google.com/file/d/1rbPI8avOXwrpAFMGu8OVKnGyXdNCi5Nz/view?usp=sharing) or visit [prepaste.github.io](https://prepaste.github.io).

### Run the parts separately

```bash
flet run notif.py            # main app: clipboard monitor + notifications
python settings.py           # settings
python redaction_viewer.py   # diff viewer for past redactions
```

### Use it as a command-line scanner

```bash
python presidio_redact.py "Contact Priya Shah at priya@example.com"

# or pipe in a file
cat message.txt | python presidio_redact.py
```

```text
Line 1 (EMAIL_ADDRESS, PERSON, PHONE_NUMBER):
Contact Priya Shah at priya@example.com or +1 555-123-4567.

Line 2 (GitHub Personal Access Token):
token = ghp_...
```

Secrets are reported by type, never printed in full.

## Your data

Settings and history live in a per-user app data folder (on Windows: `%LOCALAPPDATA%\PrePaste\`).

| File | Purpose |
|---|---|
| `settings.json` | Detector toggles, confidence, notification and history options |
| `history.json` | Local redaction history |
| `viewer_selection.json` | Which entry the diff viewer opens (falls back to the latest if missing or invalid) |

History keeps the original text so you can compare it with the redacted version. If that's a concern, turn history off in settings.

## Privacy

- Everything is processed locally
- No telemetry, no accounts, no network calls
- History is optional, user-specific and never synced

## Built with

Python · [PyQt6](https://doc.qt.io/qtforpython-6/) · [Flet](https://flet.dev) · [Presidio](https://microsoft.github.io/presidio/) · [spaCy](https://spacy.io)


## Contributing

Bug reports, new credential patterns and pull requests are welcome. If PrePaste missed a secret or flagged something it shouldn't have, open an issue with a sanitized example. That's the most useful feedback.

## License

See [LICENSE](LICENSE).

## Author

Made by [Anshul Prakash](https://github.com/TheAnshulPrakash) · [prepaste.github.io](https://prepaste.github.io)

---
