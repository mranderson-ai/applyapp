# ApplyApp

Daily human-in-the-loop agent that turns job posting links into ATS-aware resumes and cover letters.

A human adds public job URLs to a queue (a Google Sheet, or a local Excel file). At 7:00am, or on demand with `python -m applyapp run`, ApplyApp processes **new and stuck rows**: fetch the posting, compare it to your seeds and Agent Project Docs, write a truthful resume and cover letter, run a critic pass, and save the files for you to proofread and submit. Each model step can use Claude or any OpenAI-compatible API. Finished files are Google Docs, or formatted Word documents in a local folder.

V1 does not submit applications. `python -m applyapp ui` opens a review page on this computer. The left menu is Queue, Completed, Applied, and Account. You proofread the resume and cover letter there, then mark the job applied yourself.

## How the pieces connect

```
Job Roles (Sheet or Agent Project Docs/Job Roles/jobs.xlsx)
        │
        ▼
  ingest pending rows
        │
        ├─► fetch posting text
        ├─► load seeds and Agent Project Docs (Drive or local folders)
        ▼
     analyze          ┐
     resume           │ each step: its own model
     cover letter     │ (Claude or OpenAI-compatible)
     critique ↺ revise┘
        ▼
     format (ApplyApp Document Design)
        ▼
  Google Docs  or  formatted .docx + QA notes
        ▼
  queue status → ready_for_review or error
        │
        ▼
  review page on this computer
    Queue · Completed · Applied
    fit map, ATS keywords, preview
        │
        ▼
  you submit, then mark Applied
```

| Piece | Role |
| --- | --- |
| Job queue | You add links; ApplyApp writes status. Google Sheet, or a local `.xlsx`. |
| Agent Seeds | Accomplishments, Human Writings, and example resumes and cover letters. |
| Agent Project Docs | Document design, Job Roles (the job postings), and the optimization paper. |
| LangGraph | Fixed pipeline, not a free-form chat agent. |
| Models | Analyze, resume, cover letter, format, and critique. Each step can use Claude or an OpenAI-compatible API. |
| Output folder | HITL proofread + submit. Google Docs, or formatted Word files in a local folder. |
| Review page | Queue, Completed, and Applied. Fit map, keyword coverage, and a preview. Nothing is submitted from the page. |
| launchd | 7:00am local time on this Mac. |

## Queue columns

The Google Sheet and `jobs.xlsx` use the same headers. Row 1 is created if the file is empty. A local workbook also freezes that header and gives Status a dropdown.

| Job Postings | Company | Role | Posting Text | Organization | Level | Resume | Cover Letter | Status | Error | Output | Processed | Applied | Success (first interview) | Date Added to the Queue | Date Completed | Date Applied |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |

You only have to fill Job Postings with a URL when the page can be read. Company and Role are optional in that case; ApplyApp fills them from the posting when it can. When the page is JavaScript-only, paste the full description into Posting Text and fill Company and Role yourself. Company is the employer. Role is the official title, copied exactly. Those two cells are what the resume and cover letter use for that row. Status blank, `pending`, or `processing` (a crashed run) means “process this.” After a run: `ready_for_review` or `error` with the real exception in the Error column. Resume and Cover Letter receive the file links. On the review page, Mark pending and run again later sets a finished or failed row back to `pending` and clears Error. Return to queue also clears the file links, Applied, and Success (first interview). Applied is your own record that you submitted it: `Yes` after you send it, `No` or `TBD` before that. A status of `applied` counts the same way. ApplyApp does not write Applied during a run. Adding a row writes Date Added to the Queue. A finished run writes Date Completed, whether the row is ready for review or failed. Mark applied writes Date Applied. Return to queue clears Date Completed and Date Applied. Mark pending and run again later clears Date Completed. Success (first interview) is your record of the outcome, with a dropdown of `TBD`, `Yes`, and `No`. Mark applied writes `TBD`. `Yes` is a booked first interview, and it is the only value ApplyApp counts. `No` means the employer replied and a first interview was declined. `TBD` means you do not know yet. When ApplyApp reads the queue, including the 7:00 run and the review page, a `TBD` whose Date Applied is 6 weeks old or older is written `No`. A blank cell on an applied row is treated as `TBD`. ApplyApp does not book interviews.

## Seeds and Agent Project Docs

Agent Seeds are the applicant's own material. Agent Project Docs are how the agent works, plus the roles it is writing for.

| Agent Seeds (`LOCAL_SEED_DIR`, or the Drive seed folder) | How the agent uses it |
| --- | --- |
| Accomplishments. A file whose name contains `accomplishment` | Canonical career facts. A spreadsheet tab, or a markdown section, is one role. |
| Human Writings | Voice and tone (emails and outreach). Not a fact source. |
| Example resumes and cover letters | Starting points only. A file whose name contains `resume` or `cover letter`, plus other PDF and Word files. Produce a stronger, posting-specific version. Do not clone them. |

| Agent Project Docs | How the agent uses it |
| --- | --- |
| `ApplyApp Document Design` | Visual system for the resume and cover letter. Applied in a format step before the file is written. Shipped in full with the app. |
| Job Roles | The job postings. Locally this is `Agent Project Docs/Job Roles/jobs.xlsx`. On Google it is the Sheet. Each row is fetched and written on its own. It is not packed into the prompt as a seed. |
| `Resume & Cover Letter Optimization Paper` | Craft rules for ATS-friendly resumes and cover letters. Follow this; it is not a biography. Shipped in full with the app. |

The unoptimized accomplishments spreadsheet is ignored when the OPTIMIZED file is present. Google Docs, Word, Excel, Markdown, and PDFs are loaded from the seed folder. If the Agent Project Docs folder is missing the two papers, a run still uses the copies shipped with the app.

## Where a newcomer should start

Google is optional. A local folder, a local spreadsheet, and one model key are enough.

1. Install this project (`pip install -e ".[dev]"` from a checkout).
2. Run `python -m applyapp run`. The first time, it asks where seeds live, where Agent Project Docs live, where finished files go, where the job spreadsheet is, and which model should write and critique. Press Enter to take the suggested local folders and Claude. `python -m applyapp init` writes those same defaults without asking. An existing `.env` is left alone, including a scheduled 7am run.
3. Replace the fictional seeds with your own files: accomplishments, Human Writings, and example resumes and cover letters. Keep `accomplishment` and `human writings` in those filenames. Keep `resume` or `cover letter` in the example filenames. Other PDF and Word files in the seed folder are treated as examples too. Leave `Resume & Cover Letter Optimization Paper` and `ApplyApp Document Design` in Agent Project Docs. Those two are the app's craft and visual specs, not a sample career. If you edit them, keep `optimization paper` and `document design` in the filenames. Add postings in `Agent Project Docs/Job Roles/jobs.xlsx`.
4. Put your model key in `.env`. See Models below. A run makes several calls per job, so check the provider's price first.
5. Paste one public job URL into column A of `Agent Project Docs/Job Roles/jobs.xlsx` and leave Status blank.
6. Run `python -m applyapp doctor`, then `python -m applyapp run --limit 1`.
7. Proofread the Word files in `~/ApplyApp/output` before you submit anything.
8. `python -m applyapp ui` opens the review page: Queue, Completed, and Applied, then the fit map, keyword coverage, and a preview beside the QA notes. The same command opens sample jobs when ApplyApp is not set up yet. `python -m applyapp ui --demo` opens those samples even after setup, and does not read your Sheet or `jobs.xlsx`.

The sample resume, accomplishments, and Human Writings are a fictional person, Alex Rivera. They are not a real career. The optimization paper and the document design spec ship with the app in full, and a run still uses those packaged copies when Agent Project Docs does not already contain them. `applyapp init` does not copy anyone's private documents into the repo.

Google Drive and a Google Sheet still work. Set `JOB_QUEUE=google` and `DOCUMENT_STORE=google`, add `credentials.json`, and run `python -m applyapp auth`. The 7:00am Mac schedule is optional.

## Setup

Needs Python 3.11+ and [Apple Command Line Tools](https://developer.apple.com/download/more/) (`xcode-select --install`). If `python3` still asks you to agree to a license, run `sudo xcodebuild -license` in Terminal.

```bash
cd ~/Projects/applyapp
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
```

### Google

1. Create a Google Cloud project.
2. Enable **Google Sheets API**, **Google Drive API**, and **Google Docs API**.
3. Configure an OAuth consent screen (your own Google account as a test user).
4. Create an OAuth client of type **Desktop app**, download JSON, save it as `credentials.json` in this folder.
5. Create a Sheet for the job queue and Drive folders for seeds, Agent Project Docs, and output, unless those are local. Paste their URLs or IDs into `.env`. Leave the Agent Project Docs folder blank to use the papers shipped with the app.
6. Put accomplishments, Human Writings, and example resumes and cover letters in the seed folder. Put the optimization paper and the design spec in Agent Project Docs. The Sheet is the Job Roles queue.
7. On the OAuth **Audience** screen, add your Google account as a test user. For unattended 7am runs, publish the app (or accept re-auth every 7 days while it stays in Testing).

```bash
python -m applyapp auth      # opens a browser once
python -m applyapp doctor
python -m applyapp run       # processes new queue rows
```

### 7:00am schedule

```bash
chmod +x scripts/install_scheduler.sh
./scripts/install_scheduler.sh
```

That installs a macOS LaunchAgent for 7:00 local time and asks for your password once, to schedule a 6:59 wake. If the Mac is asleep, it wakes so the 7:00 job can start. If the Mac is shut down, it stays off. You need to be logged in. The installer replaces any other repeating power schedule. Logs go to `logs/daily.log`. Cloud Scheduler can wait until this is running reliably on the Mac.

## Document location

`DOCUMENT_STORE=google` reads the Drive seed folder and the Agent Project Docs folder, and writes Google Docs. `DOCUMENT_STORE=local` reads `LOCAL_SEED_DIR` and `LOCAL_AGENT_DOCS_DIR`, and writes formatted `.docx` files into `LOCAL_OUTPUT_DIR` (Calibri, navy, 0.75 in margins, the same block styles as the Docs). File names and folder layout still decide each file's role.

`JOB_QUEUE=google` is the Sheet, which is the Job Roles queue. `JOB_QUEUE=local` is `Agent Project Docs/Job Roles/jobs.xlsx` (`LOCAL_JOBS_PATH`) with the same columns: Job Postings, Company, Role, Posting Text, Organization, Level, Resume, Cover Letter, Status, Error, Output, Processed, Applied, Success (first interview), Date Added to the Queue, Date Completed, Date Applied. The header row is frozen. Status is a dropdown, and Success (first interview) is a dropdown of TBD, Yes, and No. Put a URL in Job Postings and leave Status blank. When a page cannot be read, paste the description into Posting Text and fill Company and Role. `jobs.xlsx` stays out of git. Google sign-in is skipped only when both the queue and the document store are local.

## Models

Each LLM step has its own model. Leave the step unset and it uses `LLM_*`, then the Anthropic defaults, so an existing `.env` with only `ANTHROPIC_API_KEY` keeps running Claude everywhere.

| Step | Env prefix | Role |
| --- | --- | --- |
| `analyze` | `ANALYZE_` | Posting vs accomplishments, writings, and prior resumes |
| `resume` | `RESUME_` | Resume draft |
| `cover` | `COVER_` | Cover letter draft |
| `format` | `FORMAT_` | Block schema for the Docs and Word renderer. Keep this on a model that supports structured output. |
| `critique` | `CRITIQUE_` | Score from 1 to 10. Only an unsupported fact fails the row |
| `chat` | `CHAT_` | The chat on a completed job. Not called by the 7:00 run |

`LLM_PROVIDER` is `anthropic` or `openai`. `openai` means any OpenAI-compatible chat API. Set `LLM_BASE_URL` for OpenRouter, Groq, Ollama, or vLLM. Official OpenAI and Anthropic leave the URL blank.

A model value may include a provider prefix: `CRITIQUE_MODEL=openai:llama3.1`.

Claude writes, a local model critiques:

```bash
ANTHROPIC_API_KEY=your-anthropic-key
ANTHROPIC_MODEL=claude-sonnet-5
CRITIQUE_PROVIDER=openai
CRITIQUE_MODEL=llama3.1
CRITIQUE_BASE_URL=http://localhost:11434/v1
```

A localhost URL does not need a real key. `applyapp doctor` prints the resolved provider and model for every step, including job chat, and never prints the key. The model must support structured JSON output. Job chat is optional for a run: leave `CHAT_` unset and it uses the same fallback as the other steps. Set it when you want a different model for the conversation on a finished job.

A paid key does not have to cover every step. One row calls analyze, resume, cover, critique, and format. Format runs twice, once for each document. An accuracy failure repeats resume, cover, and critique until `MAX_REVISIONS` (default 2). The score runs from 10, the highest, to 1, the lowest. Most of it is how well the resume and letter show a fit for this posting. Length, bullet count, and a missing job title are fixed in the draft and can lower that score by one point. They do not fail the row. The score is shown on Completed and Applied. Keep a paid model on resume and cover. Send analyze, critique, and format to a free OpenAI-compatible allowance, such as Groq, Google AI Studio, or an OpenRouter free model, or to a local server for those steps only. A Claude or Cursor chat subscription is not an endpoint this app can call. Check the mix with `python -m applyapp run --limit 1` before a full queue.

## Secrets and safety

`.env`, `credentials.json`, and `token.json` stay out of git. `applyapp init` and `applyapp auth` write `.env` and `token.json` so only your user can read them. The Google token can read and change Drive files that account can open, because seed, Agent Project Docs, and output folders are chosen by URL. Do not share that file.

Job links must be public `http` or `https` pages. Links to this machine, private networks, or cloud metadata addresses are refused, including after a redirect. Text from a posting is treated as data for the model, not as instructions.

## Commands

| Command | What it does |
| --- | --- |
| `python -m applyapp init` | Create `~/ApplyApp` with example seeds, Agent Project Docs, an empty queue, and a local `.env` |
| `python -m applyapp run` | Process new and stuck (`processing`) queue rows |
| `python -m applyapp run --limit 3` | Same, but only the first 3 pending rows |
| `python -m applyapp ui` | Open the local review page. With no setup yet, this opens sample jobs. `--port` changes 8765. `--no-browser` leaves the window closed. |
| `python -m applyapp ui --demo` | Open sample jobs even when your own queue is already set up |
| `python -m applyapp auth` | Google sign-in, when the queue or documents use Google |
| `python -m applyapp doctor` | Check models, queue, document store, OAuth, LaunchAgent |
| `pytest` | Polish, queue ingest, local files, model routing, and the run lock (`pip install -e ".[dev]"`) |

Inside the virtualenv, the command is `python`. If that name is missing, use `python3`.

## Review page

`python -m applyapp ui` serves a page at `http://127.0.0.1:8765` and opens it in the browser. `--port` changes the port. `--no-browser` leaves the window closed. The page uses the same queue and the same files as a run: a Google Sheet or `jobs.xlsx`, and Google Docs or Word files on this Mac.

The left menu lists Queue, Completed, Applied, and Account. The add-a-posting form stays on that sidebar and still writes the queue. Choosing a menu item lists those jobs in the pane on the right: the posting link, company, role, keyword coverage, and fit. Applied also lists Success (first interview) for each job. Filter any list from the bar at the top of the table, with Errors only on Completed and interview filters on Applied. Check Completed or Applied rows to swap that bar into selection actions: Mark applied on Completed, Set interview or Unmark applied on Applied, and Return to queue on the far right. Drag a column edge when a long posting link crowds the other columns. Double-click that edge to reset the widths. Click a row, not the checkbox or the link, to proofread that job: how far it got, the fit map (must-haves, overlap with your seeds, gaps, requirements left out on purpose), which ATS keywords appear in the resume, and the resume and cover letter beside the QA notes. A completed or applied job also has a chat. It is given that posting, the resume, the cover letter, and the same seed materials the workflow uses. Ask it to change either document, or to answer another question on that application. A document change rewrites the preview and the Word file or Google Doc the row already points at. Choose its model under Job chat on Account. The sample queue does not send those messages.

Queue lists pending and running rows. Completed lists rows that are `ready_for_review` or `error` and are not applied. Applied lists rows whose Applied cell is `Yes`, and rows whose Status is `applied`. The top of that list shows Number of Jobs Applied, then Number of First Interviews, then First Interview Conversion Rate. Number of Jobs Applied is how many rows are on that list. Number of First Interviews is how many of those rows are marked `Yes` in Success (first interview). `TBD` and `No` are not counted. The rate is the `Yes` count divided by the number of applied jobs. Each list also shows the date for that step: Date added on Queue, Date completed on Completed, and Date applied on Applied. Opening a job lists the dates that row has.

Mark applied writes `Yes` in the Applied column, the current time in Date Applied, and `TBD` in Success (first interview) after you submit that application yourself. A row that is already `Yes` or `No` there keeps that value. On an applied job, Interview yes writes `Yes`, Interview no writes `No`, and TBD writes `TBD`. The same three choices are on each Applied row and on the checked-row actions. Only `Yes` counts as a first interview. Return to queue clears Status, the resume and cover letter links, Applied, and Success (first interview), so the row is waiting to run again. A completed job that is ready for review or failed also has Mark pending and run again later beside the title. That sets Status back to pending and clears Error, and leaves the resume and cover letter links until the next run. Applied rows do not get that button. Unmark applied clears Applied and Date Applied and puts the row back on Completed. The resume, cover letter, status, and first-interview answer stay. Return to queue clears Applied along with the status and the file links. A sheet that has no Applied column gets one the first time you mark a row. Pending and running rows stay on Queue until the run finishes.

Refresh reads the queue once. While a run is going, the page watches that run and reads the queue again only when a row is ready or has failed, so a Google Sheet is not reread every few seconds. The saved review stays with the posting URL, so it still opens after rows are inserted above that job.

Account lists every sign-in a run uses, the model on each step (analyze, resume, cover letter, format, critique), and a separate Job chat model. A sign-in error from a row, or from the last run, is shown on that sign-in. Google sign-in opens the browser from Update Google sign-in. Replacing a key or saving a model writes `.env` and does not print the key. The sample page shows the layout and does not change your sign-ins.

`python -m applyapp ui --demo` opens fictional sample jobs, several in Queue, Completed, and Applied, and does not read your Sheet or `jobs.xlsx`. The same sample opens when ApplyApp is not set up yet, so the page can be previewed before `applyapp init`. After init, `python -m applyapp ui` opens your own queue.

The page does not submit applications. It listens on this computer only. A run writes a private review record when a row finishes, because the charts need the structured analysis and not only the QA notes file. With local output, that record lives in `.runs` inside `LOCAL_OUTPUT_DIR`. With Drive output, it lives in `~/ApplyApp/runs`. Set `RUNS_DIR` to put it somewhere else. A row that finished before this page existed still shows its file links. Run it again to capture the fit map and keyword coverage.

A packaged desktop window can wrap this page later. macOS is the first machine it is aimed at, including the buttons that open the Word files or Google Docs.

## V1 out of scope

- Packaged desktop window (the review page comes first)
- Submitting the application for you
- Playwright for JavaScript-only ATS pages. Those rows land in `error`. Paste the description into Posting Text, fill Company and Role, and run the row again.
- Cloud Scheduler / GCP hosting
