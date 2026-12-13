# Run the app on your own computer: step by step

This guide assumes no technical background. Follow it top to bottom. Every grey box is a command: copy it, paste it into Terminal, press **Enter**, and wait until Terminal is ready again (you see the blinking cursor after a `%` or `$`).

## What you need

- A Mac, an Ubuntu Linux computer, or a Windows 10/11 PC (through WSL); instructions for each below
- An internet connection
- About 5 GB of free disk space
- The file **Financial_Review_Incoming_Email.eml** (the email you received for the evaluation)
- About 45 minutes the first time; about 1 minute every time after that
- Optional: an Anthropic API key, if you want to ask your own questions. Without one you can still browse every recorded answer and check. To get a key: go to console.anthropic.com, sign in, open **API Keys** and click **Create Key**. Your account needs a little credit; each question costs about $0.10.

---

## On a Mac

### Step 1. Open Terminal

Press **Cmd + Space**, type **Terminal**, press **Enter**. A window with a line of text and a blinking cursor opens. You'll paste every command into this window.

### Step 2. Install Homebrew (a free installer for developer tools)

Paste this and press Enter:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

- It asks for your **Mac password**. Type it and press Enter. **Nothing appears while you type; that's normal.**
- It may ask you to press **Enter** to continue, and may install Apple's "Command Line Tools". Accept.
- This takes 5–15 minutes.
- At the end it shows **"Next steps"** with two or three commands that start with `echo` and `eval`. **Copy those lines exactly as shown and run them.**

Check it worked:

```bash
brew --version
```

You should see something like `Homebrew 4.x.x`. If you see `command not found: brew`, run the "Next steps" lines from the end of the install again.

### Step 3. Install the tools the app needs

```bash
brew install git uv tesseract clamav postgresql@16
```

This takes 10–20 minutes. Lots of text scrolls past; that's fine.

### Step 4. Download the app

```bash
cd ~ && git clone https://github.com/kartikhth-byte/financial-review-pipeline && cd financial-review-pipeline
```

### Step 5. Put the email file in your Downloads folder

Save **Financial_Review_Incoming_Email.eml** into your **Downloads** folder. Keep that exact name.

### Step 6. Start the app

```bash
bash start_demo.sh ~/Downloads/Financial_Review_Incoming_Email.eml
```

The script works through 6 steps and tells you which one it's on:

1. Checks the tools from Step 3
2. Prepares the database's search extension (builds it once, about a minute)
3. Downloads the virus-scanner's definitions (once, a few minutes)
4. Sets up the app's Python environment (once, a few minutes)
5. Runs the full pipeline on the email: virus scan, reading all 254 pages, chunking, database storage. It then confirms your result is **identical** to the recorded run; you'll see `PASS: your run reproduces the recorded run`. About 7–10 minutes.
6. Starts the app and asks for your API key

At **"API key:"**, either paste your key and press Enter (nothing appears while pasting; that's normal), or just press **Enter** to browse without asking questions.

If it stops at any point, it prints **STOPPED:** in red with the exact thing to do. Do that, then run the Step 6 command again; finished steps are skipped.

### Step 7. Use the app

Your browser opens the app by itself. If it doesn't, copy the link Terminal printed (it starts with `http://localhost:8765/?token=`) into your browser.

There are three tabs at the top:

- **Ask:** type a question and press Enter. For example:
  - What was total managed expenditure on the at-a-glance page?
  - What was the Departmental Group's net expenditure in 2024-25, and how did it change from last year?
  - Did the auditor give a clean opinion?
  - then a follow-up such as: And in 2023-24?

  Each answer shows a badge. **Checked against the report** means every number was matched to the source; **Could not be confirmed** means the app refused rather than guess. Click a **page button** to see the original page with the source highlighted.
- **Email questions:** the email's nine questions with the recorded answers, each expected value ticked.
- **How it was checked:** every check and its result.

### Step 8. Stop the app

Click on the Terminal window and press **Ctrl + C**.

### Next time

Open Terminal and run:

```bash
cd ~/financial-review-pipeline && bash start_demo.sh
```

It skips everything already done and opens the app in about a minute.

---

## On Ubuntu Linux

```bash
sudo apt update
sudo apt install -y git tesseract-ocr clamav postgresql-16 postgresql-16-pgvector pipx
pipx install uv && pipx ensurepath
sudo freshclam
```

Close and reopen Terminal, then:

```bash
cd ~ && git clone https://github.com/kartikhth-byte/financial-review-pipeline && cd financial-review-pipeline
bash start_demo.sh ~/Downloads/Financial_Review_Incoming_Email.eml
```

Then continue from Step 7 above. If your Ubuntu doesn't offer `postgresql-16`, add the official PostgreSQL package source first (instructions at postgresql.org/download/linux/ubuntu).

---

## On Windows (through WSL)

The app doesn't run directly on Windows, but it runs inside **WSL**, Windows' built-in Ubuntu. You need Windows 10 (version 2004 or later) or Windows 11.

1. **Install WSL with Ubuntu 24.04.** Click Start, type **PowerShell**, right-click it and choose **Run as administrator**, then run:
   ```
   wsl --install -d Ubuntu-24.04
   ```
   Restart the computer when asked. After the restart an Ubuntu window opens and asks you to choose a username and password (the password doesn't show while you type). Later you can reopen it from Start → **Ubuntu**.
2. **In the Ubuntu window,** follow the **On Ubuntu Linux** steps above. When you get to the start command, use the email file from your Windows Downloads folder (replace `YourName` with your Windows user name):
   ```bash
   bash start_demo.sh /mnt/c/Users/YourName/Downloads/Financial_Review_Incoming_Email.eml
   ```
3. **The browser won't open by itself.** Copy the `http://localhost:8765/?token=...` link from the Ubuntu window into your normal Windows browser (Edge or Chrome). It works there.
4. To stop the app, click the Ubuntu window and press **Ctrl + C**.

Keep the app's folder inside Ubuntu (the `cd ~` in the commands does this); running it from `/mnt/c/...` is much slower.

---

## If something goes wrong

| You see | Do this |
|---|---|
| `command not found: brew` | Run the "Next steps" lines from the end of the Homebrew install (Step 2), then close and reopen Terminal |
| `STOPPED: missing: ...` | Run the install command it prints, then run `bash start_demo.sh` again |
| Ubuntu: `sudo freshclam` says the log file is locked | The definitions are already updating in the background. Wait 5 minutes and continue |
| `could not download virus definitions` | Check your internet connection and run the command again |
| `the run stopped. Open runs/latest/EVIDENCE.md` | Run `open runs/latest/EVIDENCE.md` (Mac) to see which stage stopped and why |
| `b3_ink_coverage` reports `10 flagged regions already reviewed, 4 new` on pages 20, 163, 173 and 238 | From the app folder, run `git pull --ff-only`, then run `bash start_demo.sh ~/Downloads/Financial_Review_Incoming_Email.eml` again. The repository includes reviews of these four OCR false alarms, accepted only when the page pixels and recorded readings match. This creates a new run and preserves the failed run. If it still stops, send the new error to the author; do not bypass the check. |
| `your run does not match the recorded run` | Your computer rendered some pages differently. The app stops rather than re-read them. Send the printed lines to the author. |
| The browser doesn't open | Copy the `http://localhost:8765/?token=...` link from Terminal into your browser |
| `Address already in use` | Another program uses port 8765. Run `UI_PORT=8766 bash start_demo.sh` |
| Answers show `api_error: 401` | The API key was wrong. Stop the app (Ctrl + C), run `bash start_demo.sh` again and paste the key carefully |
| Answers say the budget is used up | Run `ANSWER_BUDGET_USD=10 bash start_demo.sh` to allow up to $10 of questions |

To remove everything, delete the `financial-review-pipeline` folder in your home folder.

**Tested:** the whole procedure, from a fresh download to the running app, on a clean Ubuntu 24.04 account. On a Mac the same pipeline runs the author's live demo, but this exact first-time setup has not been run on a clean Mac. On Windows, WSL runs the same Ubuntu 24.04, but it has not been tried on a Windows PC.
