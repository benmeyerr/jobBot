# Internship alert bot

Checks for new software and technology internships and sends each one to Discord with an apply link.
Runs free on GitHub Actions in a public repository.

## What it watches

- **Direct:** about 1,300 company job boards on Greenhouse, Ashby, Lever, SmartRecruiters and Oracle, plus Amazon.
  The company list is rebuilt from the SimplifyJobs feed on every run, so it grows by itself.
- **Feeds:** the SimplifyJobs and vanshb03 internship lists. These cover companies with no usable public API
  (Workday, Google, Meta, Microsoft, Apple and others), so those alerts arrive when the feed adds the job.

Workday boards are not polled directly because Workday rate-limits it.

## Setup

1. **Discord webhook.** In your server: channel settings > Integrations > Webhooks > New Webhook > Copy Webhook URL.
   Treat it like a password: anyone who has it can post in your channel.
2. **GitHub repository.** Create a new, empty, **public** repository, then push this folder to it.
   (Private repositories have a monthly limit on free minutes that this schedule would exceed.)
3. **Secret.** Repository Settings > Secrets and variables > Actions > New repository secret.
   Name: `DISCORD_WEBHOOK_URL`. Value: the webhook URL.
4. **Test.** Actions tab > Check for internships > Run workflow > tick the test box. A message should appear in Discord.
5. **Start.** Run workflow again without the box. The first run sends recent jobs only, then remembers everything else.
6. **Phone alerts.** Install Discord on your phone and set that channel's notifications to All Messages.

## Make it run on time (strongly recommended)

GitHub often starts scheduled runs late, sometimes by a lot. A free external timer fixes that:

1. GitHub > Settings > Developer settings > Fine-grained tokens > Generate. Limit it to this repository only,
   with the permission **Actions: Read and write**.
2. At [cron-job.org](https://cron-job.org), create a job that runs every 5 minutes:
   - URL: `https://api.github.com/repos/YOUR_USERNAME/YOUR_REPO/actions/workflows/check.yml/dispatches`
   - Method: `POST`
   - Headers: `Authorization: Bearer YOUR_TOKEN`, `Accept: application/vnd.github+json`, `Content-Type: application/json`
   - Body: `{"ref":"main"}`

A successful call returns a 2xx status.

## Options

Repository Settings > Secrets and variables > Actions > Variables:

| Variable | Effect |
| --- | --- |
| `INCLUDE_REMOTE` = `true` | Also alert on remote jobs |
| `LOCAL_ONLY` = `false` | Alert on the whole US, not only New York City and New Jersey |
| `US_ONLY` = `false` | With `LOCAL_ONLY` = `false`: also alert on jobs outside the US |
| `DISCORD_MENTION` = `@everyone` or `<@YOUR_USER_ID>` | Ping on every alert |

To change which titles match, edit `TECH` near the top of `bot.py`.

## Local checks

    python test_bot.py
    python bot.py --dry-run
