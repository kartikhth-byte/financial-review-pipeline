# Run the app on your own computer: step by step

This guide assumes no technical background. Follow it top to bottom. Every grey box is a command: copy it, paste it into Terminal, press **Enter**, and wait until Terminal is ready again (you see the blinking cursor after a `%` or `$`).

Choose **On a Mac** or **On Windows (through WSL)** below. The required Mac ink-check fix is included in the repository: no separate patch ZIP, Docker installation, or Tesseract downgrade is needed for the reported four-region issue.

## What you need

- A Mac, an Ubuntu Linux computer, or a Windows 10/11 PC (through WSL); instructions for each below
- An internet connection
- About 5 GB of free disk space
- The file **Financial_Review_Incoming_Email.eml**, supplied separately by the application owner; the repository does **not** contain this input file
- About 45 minutes the first time; about 1 minute every time after that
- Optional: an Anthropic API key with available credit, if you want to ask your own questions. Without one you can still browse recorded answers and checks. Enter the key only at the app's hidden prompt; do not put it directly in a command, file, or support message. Live questions incur API charges; the amount varies by question.

---

## On a Mac

### Step 1. Open Terminal

Press **Cmd + Space**, type **Terminal**, press **Enter**. A window with a line of text and a blinking cursor opens. You'll paste every command into this window.

### Step 2. Install Homebrew (a free installer for developer tools)

If `brew --version` already works, skip to Step 3. Otherwise paste this and press Enter:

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
5. Scans the email attachment, renders all 254 pages, reuses the recorded readings where the page pixels match, and runs reconciliation, chunking, and database checks. It then compares the reconciled cells, chunks, and page pixels with the recorded run; you'll see `PASS: your run reproduces the recorded run`. About 7–10 minutes. This setup uses `--no-answers`; it does not ask the recorded question suite again.
6. Starts the app and asks for your API key

At **"API key:"**, either paste your key and press Enter (nothing appears while pasting; that's normal), or just press **Enter** to browse without asking questions.

If it stops, keep the error message. Fix the reported problem, then run the Step 6 command again with the email path. Installed tools and existing Python environments are reused. If the pipeline did not finish and pass comparison, the retry creates a **new run**; it does not resume at the failed stage or change the failed run's records. Do not skip a failed check or manually mark the run as passed.

### Step 7. Use the app

Your browser opens the app by itself. If it doesn't, copy the link Terminal printed (it starts with `http://localhost:8765/?token=`) into your browser.

Keep Terminal open while using the app. Use the complete printed link, including its token; keep that link private and omit it from support messages.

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

The app runs on Windows through **WSL 2 with Ubuntu 24.04**, not directly in PowerShell. You need Windows 10 version 2004 / build 19041 or later, or Windows 11. See [Microsoft's WSL installation guide](https://learn.microsoft.com/en-us/windows/wsl/install) if WSL installation fails.

### Step 1. Install Ubuntu through WSL

Click Start, type **PowerShell**, right-click it and choose **Run as administrator**. Run:

```powershell
wsl --install -d Ubuntu-24.04
```

Restart Windows when prompted. Open **Ubuntu 24.04** from Start and choose a Linux username and password when asked. Nothing appears while you type the password; this is normal. If you already have Ubuntu 24.04 in WSL, open it and continue.

**Run every remaining command in the Ubuntu window, not PowerShell.**

### Step 2. Install the app's tools

```bash
sudo apt update
sudo apt install -y git tesseract-ocr clamav postgresql-16 postgresql-16-pgvector pipx
pipx install uv
pipx ensurepath
sudo freshclam
```

Use the Linux password you just created if `sudo` asks. If `freshclam` says its log is locked, the background updater may already be running; wait a few minutes. If the app later reports missing definitions, send the error to the application owner.

Close and reopen the **Ubuntu** window so the new `uv` command is available. Check:

```bash
uv --version
```

### Step 3. Download the app

```bash
cd ~
git clone https://github.com/kartikhth-byte/financial-review-pipeline
cd financial-review-pipeline
```

Keep this folder inside Ubuntu, as these commands do. Use the Windows drive only to access the supplied input file.

### Step 4. Start the app

Save **Financial_Review_Incoming_Email.eml** in your Windows Downloads folder. Replace `YourName` below with the actual folder name under `C:\Users` (it may differ from your display name). Keep the quotation marks:

```bash
bash start_demo.sh "/mnt/c/Users/YourName/Downloads/Financial_Review_Incoming_Email.eml"
```

If Downloads is redirected to OneDrive or another location, use the file's actual path. The script prepares the local database and verifies the reconstructed data as described in Mac Step 6 above.

At **API key:** paste your Anthropic key to enable live questions, or press **Enter** to browse recorded answers and checks. The key is not displayed or saved by the prompt.

### Step 5. Open and use the app

Copy the complete `http://localhost:8765/?token=...` link from Ubuntu into Edge or Chrome on Windows. Do not rely on the browser opening automatically. See Mac Step 7 for the three app tabs. Keep Ubuntu open; press **Ctrl + C** in that window to stop the app.

### Next time

Open **Ubuntu** and run:

```bash
cd ~/financial-review-pipeline
bash start_demo.sh
```

This shorter command works after the first setup has passed. If setup stopped before verification, retry with the full email path from Step 4 instead.

---

## Updating an existing installation

New clones already include the Mac ink-check fix. For an older checkout, stop the app with **Ctrl + C**, then run in Terminal (Mac) or Ubuntu (Windows):

```bash
cd ~/financial-review-pipeline
git pull --ff-only
```

If Git reports an error or local changes, send its output to the application owner; do not delete your files or force-reset the repository. After a successful update:

- If setup previously completed, run `bash start_demo.sh`.
- If it stopped at the ink check, repeat the first-start command with the email path for your platform. It creates a new run and retains the failed one.

The four reviewed flags on pages 20, 163, 173, and 238 are accepted only when the images and Reader 1 data match the reviewed inputs. Any other unreviewed region still stops the run. See [the review record](MAC_INK_REVIEW.md).

---

## If something goes wrong

| You see | Do this |
|---|---|
| `command not found: brew` | Run the "Next steps" lines from the end of the Homebrew install (Step 2), then close and reopen Terminal |
| `STOPPED: missing: ...` | Run the install command it prints, then run `bash start_demo.sh` again |
| Ubuntu: `sudo freshclam` says the log file is locked | The definitions are already updating in the background. Wait 5 minutes and continue |
| `could not download virus definitions` | Check your internet connection and run the command again |
| `the run stopped. Open runs/latest/EVIDENCE.md` | Run `open runs/latest/EVIDENCE.md` (Mac) to see which stage stopped and why |
| `b3_ink_coverage` reports `10 flagged regions already reviewed, 4 new` on pages 20, 163, 173 and 238 | Follow **Updating an existing installation** above, then retry with your platform's email path. If it still stops, send the new error to the author; do not bypass the check. |
| `your run does not match the recorded run` | Your computer rendered some pages differently. The app stops rather than re-read them. Send the printed lines to the author. |
| The browser doesn't open | Copy the `http://localhost:8765/?token=...` link from Terminal into your browser |
| `Address already in use` | Another program uses port 8765. Run `UI_PORT=8766 bash start_demo.sh` |
| Answers show `api_error: 401` | The API key was wrong. Stop the app (Ctrl + C), run `bash start_demo.sh` again and paste the key carefully |
| Answers say the budget is used up | Recorded answers remain available. Ask the application owner before changing the question budget. |

To remove everything, delete the `financial-review-pipeline` folder in your home folder.

**Validation:** the whole procedure was previously tested on a clean Ubuntu 24.04 account. On 2026-12-13, the owner reported that the Mac mini installation worked after pulling the ink-check fix; that machine reported Tesseract 5.5.5 and Leptonica 1.87.0. This is one confirmed Mac installation, not a guarantee for every macOS or dependency version. Windows instructions use Ubuntu 24.04 through WSL, but have not yet been validated on a Windows PC. No separate Tesseract downgrade is required for the four reviewed flags; if another environment produces new flags, report them rather than bypassing the check.
