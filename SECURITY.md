# Security

Please do not report security issues in public issues. Contact the repository maintainer privately.

## Deployment guidance

- Keep `.env`, Telegram session files, and the `data/` directory private.
- The dashboard is intended to bind to localhost. For remote use, put it behind an HTTPS reverse proxy with authentication and restrict access to trusted users.
- Do not expose the application port directly to the public internet.
- Rotate Telegram API or Bot API credentials if they are accidentally disclosed.
- Remove local account sessions through Telegram's active sessions settings if a device or server is lost.
