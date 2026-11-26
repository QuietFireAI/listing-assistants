# ListingAssistants Windows Quickstart Guide
### Cold-Start Installation, Touchscreen Verification & Test Data Ingestion
**Platform:** Windows 10 / Windows 11 (Standard PC, All-in-One, or Laptop)  
**Target Environment:** Clean machine or fresh developer workstation  
**Official Repository:** `https://github.com/QuietFireAI/listing-assistants`  
**Official Production Domain:** [ListingAssistants.com](https://ListingAssistants.com)


> **Words used here.** Tuple, playbook, swarm, hold, release and the other technical words are explained in plain language in [docs/GLOSSARY.md](docs/GLOSSARY.md).

---

## 0. The one-line install (recommended, 2026-10-21)

Open **Windows PowerShell** and paste:

```powershell
iex (irm https://raw.githubusercontent.com/QuietFireAI/listing-assistants/main/install.ps1)
```

For a reviewed test build, substitute its full GitHub commit SHA below.
The installer script and application will come from the same revision.

```powershell
$reviewedCommit = "PASTE_FULL_COMMIT_SHA"
$env:LA_REF = $reviewedCommit
iex (irm "https://raw.githubusercontent.com/QuietFireAI/listing-assistants/$reviewedCommit/install.ps1")
Remove-Item Env:LA_REF
```

No admin rights and no Python of your own are needed. Everything goes into
one folder, `%LOCALAPPDATA%\ListingAssistants`:

| Folder | What it is |
|---|---|
| `tools\` | uv, the program that fetches Python |
| `python\` | a private Python 3.12, used only by ListingAssistants |
| `app\` | ListingAssistants itself |
| `venv\` | its installed requirements |
| `state\` | **your records**: operator key, audit log, saved state. Kept on every reinstall |
| `playbook-show\` | the playbook show's synthetic offices |

The first run asks your name and the email you sign as. When it finishes,
two shortcuts are on your desktop:

- **ListingAssistants Desk**: your Broker Desk, on your records, opens in your browser.
- **ListingAssistants Playbook Show**: all 24 playbooks played on synthetic
  data, one fresh office each, stopping when it is your move (docs\BROKER_DESK_MANUAL.md, section 12a).

Start with **ListingAssistants Playbook Show**. It opens on
`http://127.0.0.1:8766`. The regular Broker Desk opens on
`http://127.0.0.1:8765` and starts with an empty office. If a browser
does not open, visit the address manually while the launcher is running.
Use [Demo readiness](docs/DEMO_READINESS.md) for the first three walkthroughs
and the [operator testing playbook](docs/TESTING_PLAYBOOK.md) for the full
checklist and the buyer journey.

Close the Broker Desk and Playbook Show before updating.
Review the version you intend to install before rerunning the installer.
It replaces the application and Python environment, keeps `state\` and
attests the new installation with your key. Keep your reviewed office
configuration outside the `app/` folder and point the Desk at it with
`--config-dir`. The update replaces files under `app/`, including any
configuration saved there. An interrupted update can require reinstalling
the previous version because the installer has no automatic rollback.
To remove everything, delete the
folder and the two shortcuts. Nothing reaches the outside world yet: client
messages, vendor bookings and ads stop in the desk's Outbox, marked not sent.

**Hermes.** If Hermes is installed, the installer adds ListingAssistants to
its settings (a copy of the old settings is kept as
`config.yaml.bak-listingassistants`). Start the Desk, then type
`/reload-mcp` in Hermes. Hermes then works inside your running desk: it can
read it and bring in an inquiry, and it can never sign. The block is also
saved as `hermes-mcp.yaml` in the install folder. Details:
docs\MOUNTING.md.

The steps below are the manual install, for developers.

---

## 1. Prerequisites (2 Minutes)

Before installing ListingAssistants, ensure the machine has Python installed:

### Step 1: Install Python (if not present)
1. Download **Python 3.12** (or 3.10+) from [python.org/downloads/windows](https://www.python.org/downloads/windows/).
2. Run the installer.
3. **CRITICAL:** Check the box at the bottom: **`[x] Add python.exe to PATH`** before clicking **Install Now**.
4. *(Optional)* Click "Disable path length limit" at the end of setup.

### Step 2: Open PowerShell
Press the `Windows Key`, type `powershell`, and launch **Windows PowerShell**.

Allow local virtual environments to run (one-time command):
```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```
*(Press `Y` to confirm if prompted).*

---

## 2. Download & Install (3 Commands)

<!-- diagram:install-quick - drawn in tools/doc_diagrams.py; edit it there, not here -->
```mermaid
flowchart LR
    P["Install Python"] --> G["git clone<br/>or ZIP"] --> V["python -m venv venv<br/>activate it"]
    V --> R["pip install -r<br/>requirements.txt"] --> T["python -m pytest<br/>tests_listing/"]
    T --> D["python tools/run_demo.py<br/>the six acts"] --> F["python tools/dashboard.py --html"]
```
<!-- /diagram:install-quick -->

You can install either via `git` or by downloading the official release archive:

### Option A: Using Git (Recommended)
```powershell
git clone https://github.com/QuietFireAI/listing-assistants.git
cd listing-assistants
```

### Option B: Without Git (ZIP download)
1. Open `https://github.com/QuietFireAI/listing-assistants`, click **Code**, then **Download ZIP**
   (or download "Source code (zip)" from a release page).
2. Right-click the zip file, select **Extract All...**, and extract it (e.g. to `C:\ListingAssistants`).
3. In PowerShell, `cd` into the extracted folder.

### Step 3: Create Virtual Environment & Install Dependencies
```powershell
# 1. Create a dedicated isolated virtual environment
python -m venv venv

# 2. Activate the virtual environment
.\venv\Scripts\Activate.ps1

# 3. Upgrade pip and install dependencies
pip install --upgrade pip
pip install -r requirements.txt
```

---

## 3. Verify the install

### Step 1: Run the test suite
```powershell
python -m pytest tests_listing/
```
Expect the test command to exit successfully. Some checks require a particular
platform or permission to create symlinks. Pytest shows the reason for each
skip with `-rs`. The suite takes
several minutes on Windows - every audit-log write is flushed to disk - where
Linux takes about two minutes. The suite runs every agent's rules and all 24
playbooks end to end against the real hub.

### Step 2: Run the six-act demo
```powershell
python tools/run_demo.py
```
One listing, on the real hub, with real signatures and the real audit log:
* Act 1: signed listing authorization; photography ordered from the vetted roster. The price is yours.
* Act 2: photos delivered; Agent 04 drafts from property facts and Agent 17 reviews every asset.
* Act 3: a steering phrase is flagged and never released; marketing stops on flagged copy.
* Act 4: clean assets approved, local active status recorded, and the campaign held for signed release to the synthetic Outbox.
* Act 5: a pricing question goes to the legal-line queue; no agent answers it.
* Act 6: the audit chain is verified.

### Step 3: Open the Broker Desk

```powershell
python tools\desk.py --showcase
```

Open http://127.0.0.1:8765 in your browser. Press **Next** to play the
operator scenes; when the bar turns red it is your move: press **Send**
(twice) or **Continue** / **Cancel** on the outlined card. A held message
also has **Don't send**: it signs a decline, with your reason, and that
message never goes out. Stop the desk with Ctrl+C (or Ctrl+Break). Your own
desk, on your own records, is `python tools\desk.py`. Every part of the page
is explained in `docs\BROKER_DESK_MANUAL.md`; fifteen tests, with what you
should see, are in `docs\BROKER_DESK_TESTING_GUIDE.md`.

### Step 4: Open the client funnel page
```powershell
python tools/dashboard.py --html
Start-Process dashboard.html
```
The default page reads drawers under `console-state\drawers\`. For the
one-line install, pass `--drawers "$env:LOCALAPPDATA\ListingAssistants\state\drawers"`.
For the separate hand-created example below, pass `--drawers drawers`.
The page lists each client with its stage in the funnel
(`INTAKE` -> `QUALIFICATION` -> `PRE-MARKET` -> `ACTIVE MLS` -> `IN ESCROW` ->
`CLOSED`) and any pending human decisions recorded in the drawer.

---

## 4. Try a standalone test drawer

The agents file each client's records in a per-client drawer under
`console-state\drawers\<client_id>\` as they work (listing package, approved
description, timeline, documents, CRM entries, expenses, holds). You can also
create a standalone drawer by hand and file a test document in it. This
example does not submit a listing to the dispatcher or start a playbook:

```powershell
python -c "from dispatcher.client_drawer import ClientDrawerManager; d = ClientDrawerManager('drawers').provision_drawer('listing_oak_terrace_101', 'Oak Terrace Seller', '101 Oak Terrace'); d.store_file('00', 'documents', 'property_disclosure.txt', open(r'C:\path\to\property_disclosure.txt','rb').read()); print(d.verify_hashes())"
```

The drawer gets these folders:
```text
drawers\listing_oak_terrace_101\
├── artifacts\      agent drafts
├── documents\      documents you or the agents file
├── interactions\
├── financials\
├── timeline\       pause and resolution records for human decisions
├── audit\
└── drawer_manifest.json   identity, file index, SHA-256 per file
```

Check a drawer's files against their recorded hashes:
```powershell
python tools/inspect_client_drawer.py --root drawers listing_oak_terrace_101
python tools/inspect_client_drawer.py --list      # the drawers the agents filed (console-state\drawers)
```

Files are stored unencrypted; use an encrypted volume (e.g. BitLocker) for the
drawers folder if you need encryption at rest.

---

## 5. A local model (optional)

ListingAssistants runs deterministically with no model: every agent is a rule
engine. Agent 04 can optionally have a model on this machine write the listing
remarks. With Ollama serving a model at `http://localhost:11434/v1` (no extra
Python package needed):

```powershell
python tools/restore_point.py --exam my-model-1 --model-url http://localhost:11434/v1 --model-name <model>
python tools/console.py session <your file> --model-url http://localhost:11434/v1 --model-name <model>
```

The first line asks the model the four broker exam questions and turns the
model on only if every answer passes. In the session, sign
`{"drafting": {"mode": "model"}}` to Agent 04. Details and what the checks
cover: docs/OPERATOR_TUNING_GUIDE.md, section 10.

---

## 6. Daily operator checklist

| When | Action | Command |
| :--- | :--- | :--- |
| Once | Your key, then who you are | `python tools/console.py init` then `python tools/console.py onboard` |
| Once (optional) | Text pages to your phone | `python tools/console.py pager` (asks for your Twilio details) |
| Morning | Run the daily clock (sweeps + morning briefing) on the console's log and saved state; Task Scheduler can run it | `python tools/run_sweeps.py` |
| Any time | Decisions waiting on you | a session line `{"do": "show", "what": "waits"}` |
| Any time | Client funnel page | `python tools/dashboard.py --html` |
| Any time | Recent plain-language events | `python tools/show_logs.py --tail 50` |
| End of day | End-of-day report, built from the audit chain | `python tools/show_logs.py --eod` |
| Any time | Verify the audit chain | `python tools/console.py verify` |
