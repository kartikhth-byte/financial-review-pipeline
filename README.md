# Financial review pipeline

**Ask the accounts** is a local workspace for importing email and checking financial evidence. Once the app starts, use the browser to import EML or Outlook MSG files, approve analysis costs, review file permissions, follow citations and ask questions.

Email intake runs locally on the CPU. You can inspect a case and its Admin dashboard without an API key. Sending a case or question to Anthropic requires an explicit approval in the local UI. The supervised live assessment remains pending. Read [known limitations](KNOWN_LIMITATIONS.md) before relying on the results.

## 1. Install system tools

Choose your platform below. Use a normal user account for the application. Keep the same terminal open through setup.

### macOS on Apple Silicon

Use Terminal with Homebrew and Git installed. If your prompt uses zsh, enter `bash` first.

~~~bash
brew install uv postgresql@16 pgvector tesseract clamav node
export PATH="$(brew --prefix postgresql@16)/bin:$PATH"
test -f "$(pg_config --sharedir)/extension/vector.control" || echo 'STOP. Install pgvector for PostgreSQL 16 before continuing.'
~~~

If the check prints STOP, install the pgvector extension for this PostgreSQL 16 build before continuing. For a new ClamAV install, configure freshclam from its installed example if needed and download the definitions.

~~~bash
cfg="$(brew --prefix)/etc/clamav"
if [ ! -e "$cfg/freshclam.conf" ]; then
  sed '/^Example$/d' "$cfg/freshclam.conf.sample" > "$cfg/freshclam.conf"
fi
freshclam
clamscan --version
~~~

### Windows with WSL 2 and Ubuntu 24.04 on x86-64

The Linux rehearsal used Docker. A physical Windows machine running WSL 2 has yet to be tested. If you need WSL, run this in Administrator PowerShell, restart if prompted, and complete Ubuntu’s user setup.

~~~powershell
wsl --install -d Ubuntu-24.04
~~~

Open **Ubuntu** and run the rest of the instructions there. Keep the checkout and its database under your Linux home directory. Windows files are available under `/mnt/c` in Ubuntu.

~~~bash
sudo apt-get update
sudo apt-get install -y git python3-venv python3-pip libgomp1 libgl1 libglib2.0-0 tesseract-ocr clamav clamav-freshclam postgresql-16 postgresql-16-pgvector libdigest-sha-perl nodejs
python3 -m venv "$HOME/.review-uv"
"$HOME/.review-uv/bin/python" -m pip install uv==0.13.16
export PATH="$HOME/.review-uv/bin:/usr/lib/postgresql/16/bin:$PATH"
clamscan --version
~~~

ClamAV needs current definitions. If the update service has not already downloaded them, run `sudo freshclam`. Confirm that the scanner reports a signatures date. The pipeline refuses stale definitions.

## 2. Get and check the repository

In GitHub, select the delivery branch and copy the HTTPS URL from **Code**. Clone the branch you are viewing into a new, short path. The prompts below take the HTTPS URL and branch name only. Leave credentials out of the URL.

~~~bash
cd "$HOME"
read -r -p "GitHub HTTPS clone URL: " REPO
read -r -p "Delivery branch name: " BRANCH
git clone --single-branch --branch "$BRANCH" "$REPO" financial-review &&
cd "$HOME/financial-review" &&
shasum -a 256 -c MANIFEST.sha256
~~~

Stop if cloning fails or any file does not show **OK**. A fresh clone contains the installer, application, test runner, dependency locks and evidence. No separate email, PDF or ZIP is needed for the practice run.

## 3. Prepare the CPU readers

~~~bash
bash prepare-cpu.sh
~~~

Wait for **Setup finished**. This creates local Python environments, installs the pinned packages and checks the model files against [the weight checksums](locks/weights.sha256). If setup stops, keep the error and preserve the directory. Use a fresh clone for a new installation. Do not reuse a partially initialized database.

## 4. Start the app

Run this once per session from the repository folder.

~~~bash
bash start-app.sh
~~~

Choose a temporary workspace access code at the hidden startup prompt. Keep the terminal open. Visit [the local workspace](http://127.0.0.1:8765) on the same machine and enter the code. The startup prompt takes a local code only. Enter a provider key only in the browser’s **Cost review** dialog.

## 5. Import email in the browser

1. Drag a single EML or MSG onto **Email review**, or click **Choose email**. The browser accepts one message up to 50 MiB per import. An email can have zero, one or many attachments.
2. The app inventories the message, checks it with ClamAV, processes supported content, and verifies local storage and indexing. No model call is needed. Only import material you are permitted to process locally.
3. Open **Admin dashboard** to review each stage. Select **Unexplained mismatches**, **With holds** and **With drops**. Counts can overlap. **Simulate a loss**, where available, runs on a copy. Resolve discrepancies before relying on the case.
4. Choose **Inbox** to return to saved cases or import another email. Uploading the same bytes reopens the original completed case. Keep the database and case directories together.

For an optional practice set, run `app/.venvs/stagebc/bin/python make_practice_mail.py` once from the repository root in another terminal. Choose any generated EML file from the local `practice` folder. The five synthetic examples include a discussion, a table, an ambiguous amount, nested files and a long reference chain.

## 6. Review costs and attachment use

Open **Conversation → Analyse conversation**. Reviewing the estimate is free. You can cancel here and continue inspecting local records.

- Check the subject, case identifier, number of messages and attachments, and **Review scope**. The first-pass estimate uses message size and bundled model rates. It excludes possible additional calls for implied answers, tool use and page checks. Verify rates, model access and provider-side spend limits before using a paid account.
- If authorized, enter a case budget from USD 0.01 to 2.00. New reservations stop at 80% of the entered amount. For example, a USD 1.00 case stops new reservations at USD 0.80. The same case ledger covers analysis and follow-ups. Local accounting uses estimates and cannot guarantee the final provider bill.
- Enter your Anthropic API key in the masked field. Review the disclosure, tick the consent box and click **Approve analysis**. The operator’s browser sends the key to the local process for this request. The app does not save it in the case or browser storage. Never include it in a URL or commit.
- If prompted, inspect the quoted file instructions. Choose **Use for this case**, **Limit to a measure** or **Do not use**, as available for each attachment. A locked exclusion cannot be widened. **Decide later** keeps answers paused and **Review attachments** reopens the decision. Saving permissions triggers no paid retry.

## 7. Check the conversation and ask follow-ups

Review the participants, decisions, assignments, changes to earlier instructions, open questions, attachment decisions and cited summary. Select a citation to highlight the original message. Review partial findings and any holds. Discussion-only emails can produce implied answers within the analysis budget. Where a review paused these answers, select an available draft and approve it separately.

Select **Thread only** in the header to add permitted source files, then **Use selected sources**. Open **Ask a follow-up** or choose an open question. Review the wording and press **Review cost**. Each follow-up requires a new explicit confirmation and a masked key entry. The dialog shows the remaining allowance. The aggregate follow-up limit is the smaller of USD 0.50 and the remaining case allowance. Changing source selection cannot reset it.

Keep the app running during processing. If a request is interrupted, inspect the saved case and existing reservations. A held or unresolved answer is a prompt to review the evidence. Do not delete a ledger or case to bypass a hold.

## 8. End the session

Close the browser tab. Stop the server with **Ctrl+C**, then stop this checkout’s database.

~~~bash
bash local-offline.sh stop
~~~

## Evidence and testing

- [Testing guide](TESTING.md) explains how to run the packaged offline tests and interpret the results.
- [Audit register](AUDIT.md) maps the 146 original findings to the relevant tests. A [JSON register](evidence/audit.json) is also available.
- [Validation](VALIDATION.md) distinguishes this candidate’s checks from the earlier ingestion rehearsal.
- [Known limitations](KNOWN_LIMITATIONS.md) covers interpretation, platform support, review boundaries and deferred features.

The repository excludes raw messages, attachments, credentials, database dumps, model weights and private reviewer material. The fixed question list belongs to a historical compatibility test. The local email workflow takes its input from the command line.
