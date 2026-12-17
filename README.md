# PromiseKeeper Backend

FastAPI + Aiogram-ready backend foundation for the PromiseKeeper Telegram Mini App.

## Local setup
1. Install Python 3.11+.
2. `python -m venv .venv`
3. Activate the environment.
4. `pip install -r requirements.txt`
5. Copy `.env.example` to `.env` and set BOT_TOKEN, DATABASE_URL, CRON_SECRET.
6. `uvicorn app.main:app --reload`

API docs: `/docs`

## Important implementation status
This repository is the first backend implementation package, not a verified production release.
The core account exchange, session authentication, promise creation, primary transitions,
event history, notifications, and overdue processing are implemented. Telegram reminder
delivery, contacts/invites management, dispute-resolution consent, mutual release, full
statistics/streak calculations, rate limiting, migrations, automated tests, and the bot
webhook/outbox worker still require implementation and verification before production.
Do not deploy as a finished product yet.

## Security
Never commit `.env` or Telegram bot tokens. Use Render environment variables.
