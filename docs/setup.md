# Setup

## 1. Discord app
1. [Developer Portal](https://discord.com/developers/applications) → New Application → Bot → copy the **token**.
2. Bot → turn on **Server Members** and **Message Content** intents.
3. OAuth2 → URL Generator → scopes `bot` + `applications.commands`, permission `Administrator` → open the link to invite it.

## 2. `.env`
```env
DISCORD_TOKEN=          # from step 1
MONGO_URI=              # MongoDB connection string, must be a replica set (Atlas is, a standalone mongod isn't)
OTP_SECRET=             # any long random string
ENCRYPTION_KEY=         # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
INDEX_KEY=              # python -c "import secrets; print(secrets.token_hex(32))"
EMAIL_SENDER=           # gmail address for verification emails
EMAIL_PASSWORD=         # gmail app password

# optional
REDIS_URL=              # default redis://localhost:6379 (docker sets it), "none" disables caching
OPENAI_API_KEY=         # AI games / receipt reading
OPENAI_BASE_URL=
LLM_MODEL=              # default gemini-2.5-flash
MAPILLARY_TOKEN=        # /geoguess
LAVALINK_SERVER_PASSWORD=
YOUTUBE_REFRESH_TOKEN=  # music, see step 4
```
> Don't change `ENCRYPTION_KEY` / `INDEX_KEY` later, saved verification data becomes unreadable.

## 3. Google (attendance forms, receipts)
1. Google Cloud → enable **Drive** and **Forms** APIs.
2. Google Auth Platform → Clients → Create client (**Desktop**) → download as `client-secret.json`.
3. Audience → add your Google account as a test user.
4. `python token_generator.py` → sign in → writes `token.json`.

## 4. Run
```sh
docker compose up -d
```
Starts the bot, Redis and Lavalink. Slash commands sync on startup.

**Music (optional):** `docker logs societybot-lavalink` → open the google.com/device link with a **burner** account → `python youtube_token_generator.py` → add the printed line to `.env` → `docker compose up -d` (`restart` doesn't re-read `.env`).

**Without Docker:** run Redis yourself, then `uv sync && uv run python bot.py`. Music is off unless `WAVELINK_URI` is set.

`config.yml` is created on first run (economy and email settings).
