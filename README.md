# Telegram Chat Radar

A self-hosted, read-only monitor for Telegram groups. Connect a Telegram user account, add groups that account already belongs to, define word or phrase criteria, and review matching messages in a private dashboard. Optional notifications go to a Telegram chat you configure.

The application does not join groups, post to groups, or contact message authors. It does not inspect private conversations or outgoing messages.

## Features

- Monitor public or private groups where your connected account is already a member.
- Match whole words and phrases, with optional stop phrases.
- Scan new messages on a schedule or on demand, with resumable cursors and Telegram FloodWait handling.
- Review matched text, author, group, timestamp, and source-message link.
- Deduplicate repeated messages and block authors from future collection.
- Optionally send match notifications through a Bot API bot.
- Keep the dashboard bound to localhost and protected with HTTP Basic authentication.

## Requirements

- Python 3.11 or later.
- A Telegram API ID and hash from [my.telegram.org](https://my.telegram.org).
- A Telegram account that is allowed to access the groups you add.

## Install

```sh
git clone https://github.com/nicolemartynova/telegram-chat-radar.git
cd telegram-chat-radar
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set `API_ID`, `API_HASH`, and a unique `WEB_PASSWORD` of at least 16 characters in `.env`.

Log in the Telegram account. Telegram will ask for the phone number, login code, and (if enabled) the two-step verification password in the terminal:

```sh
python -m radar.main account-login
```

Start the dashboard:

```sh
python -m radar.main
```

Open <http://127.0.0.1:8080> and authenticate using `WEB_USER` and `WEB_PASSWORD`. The first scan starts at the time you add each group; older history is not backfilled.

## Remote access

By default the server refuses to bind outside localhost. For remote use, keep it bound to localhost and put it behind a reverse proxy that provides HTTPS and authentication. Do not expose port 8080 directly to the internet. Restrict access to the dashboard: it contains message text and Telegram identifiers.

## Optional Bot API notifications

Create a bot with BotFather, add it to a private destination chat, and set `MONITOR_BOT_TOKEN` and `MONITOR_NOTIFY_CHATS` in `.env`. The bot sends notifications only to the configured chat IDs; it does not join or read monitored groups. Keep the token secret.

## Local data and privacy

The `data/` directory contains Telegram session files and a SQLite database with monitored group identifiers, criteria, matched message text, author identifiers/usernames, timestamps, and notification delivery state. These files are excluded from Git and should stay on a private, access-controlled device or server. Back them up securely or remove them when no longer needed. The software does not encrypt this data at rest.

Only monitor groups where you have permission to do so and follow Telegram's terms, applicable privacy rules, and group expectations. This project is self-hosted; it does not send collected data to a project operator.

## Configuration

| Variable | Purpose | Default |
| --- | --- | --- |
| `API_ID`, `API_HASH` | Telegram client credentials | Required |
| `WEB_USER`, `WEB_PASSWORD` | Dashboard authentication | `radar`, required password |
| `HOST`, `PORT` | Local web bind | `127.0.0.1:8080` |
| `TIMEZONE` | Display timezone for notifications | `UTC` |
| `DATA_DIR` | Private database and session directory | `./data` |
| `MONITOR_BOT_TOKEN` | Optional Bot API token | Disabled |
| `MONITOR_NOTIFY_CHATS` | Comma-separated notification chat IDs | Disabled |

## License

MIT. See [LICENSE](LICENSE).
