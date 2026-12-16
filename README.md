# Financial review pipeline

Import an email, inspect what happened to each attachment, and check the evidence for the records stored in PostgreSQL. The included local launcher runs on CPU with **$0 in paid API calls**. It requires no provider credentials or GPU. The first installation downloads public dependencies and model files.

**Round 2 release candidate · source `2da368a`.** The targeted review cleared the cross-reference correction. The offline workflow covers intake, scanning, extraction, indexing and inspection. Live answers and supervised acceptance are pending. See [known limitations](KNOWN_LIMITATIONS.md) and [validation results](VALIDATION.md) before using the output.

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

## 4. Read one email

Generate five synthetic messages once. They cover a whole-euro table, an ambiguous number, a thread without attachments, a nested ZIP, and two reports with a long reference chain.

~~~bash
app/.venvs/stagebc/bin/python make_practice_mail.py
MAIL="$PWD/practice/whole_euros.eml"
bash local-offline.sh read "$MAIL"
~~~

For another case, set `MAIL` to the absolute path of a different `.eml` or supported Outlook `.msg` file and repeat only the last command. The web upload control is for PDFs. Import email through the terminal.

ClamAV checks the input. The pipeline inventories the message and attachments, reads PDF text and layout with local readers including Docling and Tesseract, then stores and indexes the records. The command checks document receipts against the database. Look for **Recomputed the stage checks** and the case location. A hold, exclusion or error needs inspection. Preserve the original folder if a run stops.

## 5. Inspect the case

Use the same terminal and the same `MAIL` as in step 4. The first 24 characters of the email’s SHA-256 identify its case.

~~~bash
CASE="$PWD/cases/email-$(shasum -a 256 "$MAIL" | cut -c1-24)"
bash local-offline.sh view "$CASE"
~~~

Choose a temporary access code at the hidden prompt. Open [the local interface](http://127.0.0.1:8765) and enter the code. Keep this terminal running while you inspect the case.

1. Select the case and document. Open **Admin dashboard** (**Admin** on a small screen).
2. Select **Unexplained mismatches** first. Investigate any nonzero result. Then check **With holds** and **With drops** for the affected items and reasons. One check can include both held and dropped items.
3. Where available, **Simulate a loss** runs on a temporary copy. Confirm that the missing items are reported.
4. For an existing answer record, review the cited sources, calculations and final answer separately. Under **References**, use **Next unresolved** to inspect a branch that could not be followed. The practice run generates no live answers.

An **intake budget disabled** conversation hold is expected with this launcher. Attachment access may remain locked. Do not treat a zero mismatch count as proof of financial accuracy or permission to open a document.

Press **Ctrl+C** to exit the interface, then stop the local database.

~~~bash
bash local-offline.sh stop
~~~

To reopen a case, use **view** with its original folder. The launcher refuses a second **read** of the same file in this checkout. Keep the case folder and its database together and private.

## Evidence and testing

- [Testing guide](TESTING.md) explains how to run the packaged offline tests and interpret the results.
- [Audit register](AUDIT.md) maps the 146 original findings to the relevant tests. A [JSON register](evidence/audit.json) is also available.
- [Validation](VALIDATION.md) distinguishes this candidate’s checks from the earlier ingestion rehearsal.
- [Known limitations](KNOWN_LIMITATIONS.md) covers interpretation, platform support, review boundaries and deferred features.

The repository excludes raw messages, attachments, credentials, database dumps, model weights and private reviewer material. The fixed question list belongs to a historical compatibility test. The local email workflow takes its input from the command line.
