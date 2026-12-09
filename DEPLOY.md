# Deploy the TFx bot to Railway (no terminal, all browser)

You'll put the files on GitHub, then point Railway at them. Railway keeps
the bot running 24/7. Total time ~10 minutes.

Files this folder must contain before you start:
`bot.py`, `requirements.txt`, `Procfile`, `.python-version`
(README.md and DEPLOY.md can come along too — they don't hurt.)

---

## Part A — put the files on GitHub

1. Make a free account at **github.com** (if you don't have one).
2. Top-right **+** → **New repository**.
3. Name it `tfx-bot`. Set it to **Private**. Click **Create repository**.
4. On the next page click **uploading an existing file** (the link in the
   middle), then drag in: `bot.py`, `requirements.txt`, `Procfile`,
   `.python-version`.
5. Click **Commit changes**.

## Part B — deploy on Railway

1. Make a free account at **railway.app** — sign in with GitHub so it can
   see your repo.
2. **New Project** → **Deploy from GitHub repo** → pick `tfx-bot`.
3. Railway starts building. It will fail or idle at first because the
   token isn't set yet — that's expected. Fix it in the next step.
4. Open the service → **Variables** tab → **New Variable**, add these two:
   - `BOT_TOKEN` = your token from BotFather
   - `ADMIN_CHAT_ID` = `0`  (temporary — you'll change it in a minute)
5. It redeploys automatically. Once the logs show `TFx bot starting…`,
   message your bot `/whoami` in Telegram. Copy the number it replies.
6. Back in **Variables**, change `ADMIN_CHAT_ID` from `0` to that number.
   It redeploys. Done — you're now the agent.

## Part C — keep the data (important)

Railway wipes the filesystem on every redeploy, so the SQLite database
(submissions, NDAs) would reset. To keep it:

1. In the service, go to **Settings** → **Volumes** → **New Volume**.
2. Mount path: `/data`
3. Go back to **Variables**, add one more:
   - `TFX_DB` = `/data/tfx.db`

Now the database lives on the volume and survives redeploys.

---

## Updating the bot later

Edit a file on GitHub (or re-upload it), commit — Railway redeploys
automatically. No terminal, ever.

## Cost

Railway gives a small free trial credit, then it's about $5/month for a
always-on bot this size. Render and Fly.io are similar; the steps map
across closely.
