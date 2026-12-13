# Job Agent — setup (about 20 minutes)

## 1. Edit your details
- `profile.yaml`: add LinkedIn, portfolio, notice period, expected CTC.
- `config.yaml`: adjust titles to search. Leave `auto_apply.enabled: false` for now.
- Replace `resume.pdf` if you update your resume (and update `resume.txt` to match).

## 2. Get an Anthropic API key
console.anthropic.com -> API Keys -> Create key. Add a few dollars of credit.
(A run scoring 40 jobs costs roughly a few cents to under a dollar depending on the model.)

## 3. (Optional) Telegram alerts
1. In Telegram, message @BotFather -> /newbot -> copy the bot token.
2. Send any message to your new bot, then open
   https://api.telegram.org/bot<TOKEN>/getUpdates and copy `chat":{"id": ...}`.

## 4. Put it on GitHub (PRIVATE repo — it contains your resume and phone number)
1. github.com -> New repository -> name `job-agent` -> **Private**.
2. Upload all files from this folder (drag and drop works), including the `.github` folder.
3. Repo -> Settings -> Secrets and variables -> Actions -> New repository secret:
   - `ANTHROPIC_API_KEY`
   - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (optional)
4. Repo -> Settings -> Actions -> General -> Workflow permissions -> **Read and write**.

## 5. First run
Actions tab -> job-agent -> Run workflow. Check:
- `data/applied.csv` — every job seen, its score and status
- `out/<date>/*.md` — tailored summary, bullets and cover letter per matching job
- Telegram message with the shortlist

It then runs on its own every 12 hours.

## 6. Add company boards (more jobs)
Open a company's careers page and look at the URL:
- `boards.greenhouse.io/acme` or `job-boards.greenhouse.io/acme` -> add `acme` under `greenhouse:`
- `jobs.lever.co/acme` -> under `lever:`
- `jobs.ashbyhq.com/acme` -> under `ashby:`

## 7. Turn on auto-apply (only after 3-4 good runs)
1. Set `auto_apply.enabled: true`, keep `dry_run: true`. Runs will fill Greenhouse forms but not submit;
   status becomes `dry_run_ok` or `needs_review`.
2. If the statuses look right, set `dry_run: false`. Only Greenhouse jobs scoring >= 80 whose forms need no custom
   answers are submitted. Everything else stays in your review list for you to apply manually.

## Your hard rules (in config.yaml)
- `remote_only: true`: hybrid/on-site roles are rejected (score -100).
- `full_time_only: true`: internships, part-time, contract, freelance are rejected (score -100).
- `min_ctc_lpa: 12`: salaries are converted to INR per year using a live exchange rate (USD, EUR, GBP...) and
  compared. Below 12 LPA = rejected. Salary not listed = small penalty, goes to your review list, never auto-applied.
- Rejected jobs are still logged in `data/applied.csv` with the reason, so you can audit the agent.

## Notes
- GitHub's scheduled runs can be delayed a few minutes and pause if a repo has no activity for 60 days.
- Greenhouse form layouts vary; the auto-fill is best effort and untested against every company.
- Do not automate LinkedIn/Indeed: it violates their terms and risks your account.
