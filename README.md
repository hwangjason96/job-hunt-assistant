# Job Hunt Assistant

A personal, single-user job-search tool that runs on your own computer. It finds job openings, ranks them against what you want, writes a tailored resume for each opening you choose, and finds people worth contacting at your target companies. The tool never submits an application and never sends a message. It gives you a resume PDF, a link to the job posting, and draft messages you can edit and send yourself.

Everything is stored locally in one SQLite database and a folder of generated resumes. The AI model can run on your own machine through [Ollama](https://ollama.com), so your resume never has to leave it. You can also pick a hosted model (Claude, OpenAI, Gemini, or any OpenAI-compatible service).

> **The full design is in [`SPEC.md`](SPEC.md).** That file is the build brief the app was made from. It covers every feature, scoring formula, rule and data table in detail. This README explains what the app does, how to install and run it, and where things are in the code. If the two ever disagree, the SPEC is the reference for intended behavior.

---

## Contents

- [What it does](#what-it-does)
- [Ground rules](#ground-rules)
- [Requirements](#requirements)
- [Installation](#installation)
- [Everyday use](#everyday-use)
- [First run](#first-run)
- [Choosing an AI model](#choosing-an-ai-model)
- [API keys](#api-keys)
- [Using the app](#using-the-app)
- [How jobs are scored](#how-jobs-are-scored)
- [How resumes are tailored](#how-resumes-are-tailored)
- [Configuration](#configuration)
- [Where your data lives](#where-your-data-lives)
- [Project layout](#project-layout)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Out of scope](#out-of-scope)

---

## What it does

| Area | What you get |
| --- | --- |
| **Today** | The home page. It shows hires in your industry from the Bureau of Labor Statistics (latest published month, change, 12-month trend), news about your target companies, and OPT, CPT and immigration news. Nothing is searched automatically when the app starts. |
| **Jobs** | Press **Search jobs** to find new openings from Adzuna, Google's jobs panel (through SerpAPI, optional) and your target companies' own careers feeds (Greenhouse, Lever, Ashby). Each opening is scored from 0 to 1000 with a visible breakdown and sorted into "Jobs you qualify for" or "Jobs asking for more than you have". Each one gets **Apply**, **Unsure** or **Discard**. |
| **Resumes** | **Apply** gives you a resume for that opening. Strong matches get a freshly tailored resume that you can edit line by line in the browser. Weaker matches reuse the closest resume you already have. Every resume is saved in the resume library. |
| **People** | **Search people** looks for people at your target companies who hold the job you want, using team pages, GitHub and personal sites. It keeps a person only when a second page confirms them, and drafts a short message when it finds a contact method. **Find a friend** looks for people whose background is like yours (your school or schools near your areas, your skills, your field) on GitHub and, with a search key, on the web. |
| **Specs** | Edit your preferences, example job descriptions, master resume, example resumes, qualifications, labor industry and settings at any time. Saving a change rescores every stored job. |
| **I got the job!** | A confetti button. You can then mark which opening it was. |

## Ground rules

These shape the whole design (see SPEC section 2):

- **Local first.** Your data never leaves your machine, except the specific text sent to a search API, or to a hosted model if you chose one.
- **Never invent experience.** Every line in a generated resume must trace back to an item in your master resume. The model may select, reorder and reword. The code rejects any bullet that adds a number, employer, tool or credential its source item does not contain.
- **Polite fetching.** The app respects robots.txt, caches pages and limits itself to about one request per second per site.
- **No scraping** of LinkedIn, Indeed, Handshake or Google's result pages.
- **Secrets stay out of the repo.** Search keys go in `.env`, which git ignores. AI model keys go in your operating system's keychain.

## Requirements

- **macOS** (Linux works for most things; Windows is not supported)
- **Python 3.11 or newer**
- **curl**, used by `run.sh`
- **Optional:**
  - [Ollama](https://ollama.com), to run the AI model on your own machine. Without it, only hosted models are offered.
  - **Pango**, which the HTML-to-PDF writer needs (`brew install pango`)
  - **LaTeX** (BasicTeX is enough), which typesets resumes in the classic LaTeX style (`brew install --cask basictex`). Without it, resumes use a plainer HTML-based layout.
- Disk: a few hundred MB for Python packages, plus the local model you choose (about 0.8 GB to 17 GB)

### Before you install (a new Mac)

A Mac that has never been used for programming is missing the tools `install.sh` relies on. Install these first, in this order:

1. **Apple's Command Line Tools** (not the full Xcode). They provide `git` and the compilers Homebrew needs:

   ```bash
   xcode-select --install
   ```

2. **Homebrew**, which `install.sh` uses to offer Ollama, Pango and LaTeX:

   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```

   On Apple Silicon, run the two `eval` lines its installer prints at the end, or `brew` will not be found.

3. **Python 3.11 or newer.** The `python3` that comes with the Command Line Tools is 3.9, which is too old:

   ```bash
   brew install python@3.12
   ```

**Without Homebrew:** install Python from <https://www.python.org/downloads/>, Ollama from <https://ollama.com/download>, and BasicTeX from <https://tug.org/mactex/morepackages.html>, and download this repository as a ZIP instead of using `git clone`. `install.sh` finds all of these. BasicTeX on its own is enough for Apply to write PDFs.

**Why this matters:** on a fresh Mac, `/usr/bin/python3` is only a placeholder that opens Apple's "install developer tools" dialog. `install.sh` then reports that Python was not found.

## Installation

```bash
git clone <this repository>
cd job-hunt-assistant
./install.sh
```

`install.sh` is safe to run as many times as you like. Each step explains what it's doing:

1. Finds Python 3.11 or newer and checks for `curl`.
2. Checks for Ollama and asks before installing it.
3. Creates the `.venv` virtual environment and installs `requirements.txt`. It also checks for Pango and LaTeX and offers to install each through Homebrew.
4. Creates `.env` from `.env.example` if you don't have one yet. It never overwrites an existing `.env`.
5. Hands over to `run.sh`, which starts Ollama and opens the app in your browser.

Choosing and downloading the AI model happens inside the app, not in the installer.

## Everyday use

```bash
./run.sh
```

This starts Ollama if it is installed and not running, starts the app at <http://127.0.0.1:8787>, and opens your browser. If the app is already running, it just opens the browser.

To stop it, use the **Quit** button in the app or press Ctrl+C in the terminal. If openings you saw this session still have no choice, Quit warns you that they will be discarded.

To use a different port, set `JHA_PORT`:

```bash
JHA_PORT=8800 ./run.sh
```

## First run

The first time you open the app, it walks you through:

1. **Choosing an AI model** (see below). This comes first because the rest of setup needs it.
2. **API keys** for online sources. Each can be skipped; a skipped source is turned off.
3. **Preferences:** ranked lists of job areas, job titles and target companies, plus a threshold income.
4. **Example job descriptions** you consider ideal. Paste them in or load PDF, DOCX or text files. The model pulls out weighted key phrases from them, which you can review.
5. **Master resume:** a PDF, DOCX or pasted text. The model sorts it into sections and shows you the result to correct before anything is saved.

You can change all of this later in **Specs**.

## Choosing an AI model

The setup screen (also under **Specs → Settings**) offers:

| Option | Runs on | Cost | Your resume leaves your machine? |
| --- | --- | --- | --- |
| Local, recommended for this machine | Ollama | Free | No |
| Local, smaller and faster | Ollama | Free | No |
| Local, already installed | Ollama | Free | No |
| Hosted, preset: Claude, OpenAI, Gemini | The provider | Billed to your account | Yes |
| Hosted, custom (OpenRouter or any OpenAI-compatible URL) | The provider | Billed to your account | Yes |

- Local models are listed in `config/models.yaml` (Gemma 3 and Llama 3.2 sizes). Models that need more memory than your machine has are greyed out.
- The app asks before downloading and shows a progress bar.
- Every choice is tested with a short JSON request before it's saved.
- For hosted services, **Load the model list** asks the service which models it currently offers.
- A small embedding model (`sentence-transformers/all-MiniLM-L6-v2`) is downloaded automatically. It is used for similarity scoring and is not a choice you make.

Switching models never affects your saved data.

## API keys

Search keys live in `.env` (see [`.env.example`](.env.example)). You can type them into the app instead, which writes `.env` for you.

| Key | Needed for | Sign up |
| --- | --- | --- |
| `BRAVE_API_KEY` | Web search: careers pages, fallback search, people search, news | <https://brave.com/search/api/> |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Broad job discovery | <https://developer.adzuna.com/> |
| `SERPAPI_KEY` *(optional)* | Google's jobs panel | <https://serpapi.com/> |
| `GITHUB_TOKEN` *(optional)* | More GitHub profile lookups per hour | <https://github.com/settings/tokens> (no permissions needed) |
| `BLS_API_KEY` *(optional)* | More labor statistics requests per day | <https://data.bls.gov/registrationEngine/> |

AI model keys (Claude, OpenAI, Gemini, custom) are **not** stored in `.env`. They go in the system keychain through the `keyring` library.

## Using the app

The screen has a main page on the left and a narrow side panel on the right. The side panel holds **Today**, **Jobs**, **People**, **Specs**, the eight most recently opened jobs, people and resumes, **I got the job!** and **Quit**.

### Jobs

- **Search jobs** runs every source, removes duplicates and shows only openings you haven't seen before. **Stop search** ends the run and keeps what was already found.
- Click any opening to see its description, score breakdown, what it asks for that your resume does not have, and a link to the posting.
- Adzuna only provides a snippet of each posting. **Fetch the full posting** reads the whole page, or lets you paste the text.
- **Unsure** openings wait in their own bucket. The first job search of each session checks whether each one is still open. Nothing is removed from the bucket automatically.
- **Discard** hides an opening for good, even if another source finds it again.
- You can paste any job description to score it.

### Specs

| Tab | What it holds |
| --- | --- |
| Preferences | Ranked job areas, titles, target companies, threshold income |
| Example job descriptions | Your ideal postings, and the key phrases taken from them |
| Master resume | Every role, bullet, project, skill, education entry and certification. You can load another resume version (only what's new is added) or describe something in plain language for the model to turn into resume items. |
| Example resumes | Resumes whose writing style you like (PDF, DOCX or text, several at once). The model copies their tone, structure and bullet style when it tailors or rewords your resume, but never their facts. |
| Qualifications | The education level and years of experience read from your resume, which you can override |
| Labor industry | The industry whose hires appear on Today. The model can suggest one. |
| Settings | AI model and online-source keys |

Every saved change rescores all stored jobs and reports what moved. **Search again now** runs a new job search with your updated specs.

### People

- **Search people** works through your target companies a few at a time. It picks people by your **preferred job titles**, not by job openings:
  - On a company team page, anyone whose title is close to any of your titles is kept.
  - When a company has no usable team page, it falls back to GitHub's people search. That search uses only your **first two** titles, so put the role you most want to meet people in near the top of the list.

  It gives each person a confidence level (high when two separate pages agree), lists every source link and the date their page was fetched, and shows any contact details that appear on their pages word for word. A title taken from the search rather than from the person's own profile is marked "title not confirmed".
- Every person has **Edit details**, notes, and an editable message box with **Draft a message with the LLM** and **Copy message**. Fields you edit are never overwritten by later searches.
- **Find a friend** looks for people with a background like yours, wherever they work:
  - **Schools near you count too.** Universities and colleges within 40 miles of your preferred areas and your own school are looked up on OpenStreetMap. You can add more under `friends.nearby_schools` in `config/people.yaml`.
  - **GitHub's people search**, by your title, schools, nearby schools, skills, field and areas (using GitHub's `location:` filter).
  - **Web search**, with a Brave key, for GitHub profiles and personal sites. The model reads a personal site only if the page gives one person's name, and every line it returns is checked against the page.
  - **A second page, as in Search people.** Each person's own website is read. When it names them, their experience and published contact details are added and their confidence rises from low to medium.
  - People are grouped into *Has the job you want*, *Looking for work* and *Works in another field*. Living near your areas is noted, but never qualifies someone on its own.

## How jobs are scored

Each opening gets five component scores from 0 to 1000. The total is their weighted average; the weights are equal by default and set in `config/scoring.yaml`.

Embeddings are computed on the CPU, so each job's description is embedded only once. A page found by the web-search fallback is embedded to compare it with your example descriptions, and that same vector is stored with the job.

| Component | How it works |
| --- | --- |
| Location | Rank points of your best matching area, minus one point per mile from its center. Remote jobs score as your top area. |
| Company | Rank points if the company is on your target list. Names are matched as whole words, and `config/aliases.yaml` links names like Alphabet and Google. |
| Title | Embedding similarity to each preferred title × that title's rank points |
| Description | Similarity to your example descriptions, half of it from weighted key-phrase overlap |
| Income | 1000 at or above your threshold, falling to 0 at half of it. 500 if no salary is listed. |

Rank points start at 1000 for your first choice and drop by 100 for each later one, to a minimum of 100.

Separately, **Do you qualify?** compares the posting's *required* education, years of experience and skills with your resume. This is done in code, not by the model, and lines marked "preferred" or "a plus" are ignored. The result decides which of the two lists an opening appears in. See SPEC sections 7 and 7.2.

## How resumes are tailored

When you press **Apply**:

- **If the job's score is below 30% of today's top score,** the app reuses the saved resume written for the most similar job. If you have none yet, it uses your master resume.
- **If the score is at or above 30%** (the "Resume Massager"):
  1. The model rates every master-resume item for relevance to this job.
  2. The app builds a draft that fits the page limit and orders sections by relevance. With little experience in your target field, the resume leads with education and projects.
  3. The model rewords bullets toward the posting's language. It follows wording you chose in past edits and the style of your example resumes.
  4. **Code checks every bullet.** A bullet that adds a fact its source item doesn't have goes back to the original wording.
  5. You get a PDF plus an **interactive editor**. Click any line to edit it, ask for alternative wordings, or hide, reorder and restore lines.
  6. Your edits are remembered and suggested next time. If you make the same edit twice, the app offers to update your master resume.

PDFs are typeset with LaTeX when it is installed (`app/templates/resume_preamble.tex`), and with an HTML template otherwise (`app/templates/resume.html`). The model never writes LaTeX; code does the typesetting. See SPEC section 8.

## Configuration

Every tuning constant is in a YAML file in `config/`. Edit a file and restart the app.

| File | Controls |
| --- | --- |
| `models.yaml` | Local model list (Ollama tags, memory needs, download sizes), hosted presets, embedding model |
| `scoring.yaml` | Component weights, rank points, the 30% apply threshold |
| `qualifications.yaml` | Education, experience and skills weights and the cut-off between the two job lists |
| `tailoring.yaml` | Relevance cut-offs, section order, page limit, PDF engine (`auto`, `latex`, `html`), edit-memory settings |
| `sources.yaml` | Job sources, manual careers pages, fallback-search thresholds, news outlets and topics |
| `aliases.yaml` | Other names for companies (Alphabet ↔ Google) |
| `people.yaml` | People search limits; Find a friend settings (nearby-school radius, schools to add by hand, search and site-reading limits); message word limit |
| `labor.yaml` | BLS industries and series ids |

Environment variables:

| Variable | Effect |
| --- | --- |
| `JHA_PORT` | Port used by `run.sh` (default `8787`) |
| `JHA_DATA_DIR` | Where the database and resumes are kept (default `./data`) |
| `JHA_PDF_ENGINE` | Forces `latex` or `html` for PDFs |

## Where your data lives

| What | Where | In git? |
| --- | --- | --- |
| Database (preferences, resume, jobs, people, news, edit history) | `data/app.db` | No |
| Generated resume PDFs and JSON | `data/resumes/` | No |
| Search API keys | `.env` | No |
| AI model API keys | OS keychain | No |
| Python environment | `.venv/` | No |

All of these are listed in `.gitignore`. To start over, quit the app and delete `data/`. A fresh, empty database is created the next time the app starts. The tables are described in SPEC section 9 and created in `app/db.py`.

## Project layout

```
job-hunt-assistant/
├── SPEC.md               Full design brief: features, rules, formulas, data model
├── README.md             This file
├── install.sh            One-time setup (safe to rerun)
├── run.sh                Everyday launcher
├── requirements.txt      Python dependencies
├── .env.example          Template for .env (search keys)
├── config/               YAML settings (see Configuration)
├── app/
│   ├── main.py           FastAPI app and every /api route
│   ├── config.py         Paths, YAML loading, .env reading and writing
│   ├── db.py             SQLite schema and helpers
│   ├── llm/              LLM interface: OpenAI-compatible and Anthropic adapters
│   ├── llm_setup.py      Model choice screen: memory check, Ollama pulls, tests
│   ├── embeddings.py     Local sentence-transformers embeddings
│   ├── search/           Search provider (Brave; Serper and SerpAPI stubs)
│   ├── sources/          Adzuna, Google jobs, Greenhouse/Lever/Ashby, careers pages
│   ├── discovery.py      Runs a job search: sources, dedup, progress, stop
│   ├── jobs.py           Job storage, choices, Unsure bucket, recheck
│   ├── scoring.py        The five score components
│   ├── qualify.py        "Do you qualify?" checks
│   ├── specs.py          Preferences, example descriptions, key phrases, example resumes
│   ├── resume.py         Master resume: file reading, LLM parsing, merging
│   ├── tailor.py         Allocation, drafting, rewording, fact checks, the 30% rule
│   ├── editor.py         Interactive resume editor and alternative wordings
│   ├── memory.py         Edit memory
│   ├── render.py         PDF rendering (LaTeX or HTML)
│   ├── latex.py          LaTeX typesetting
│   ├── people.py         Search people: team pages, GitHub, personal sites, drafts
│   ├── friends.py        Find a friend
│   ├── labor.py          BLS JOLTS labor statistics
│   ├── news.py           Company and immigration news
│   ├── geo.py            Place lookup for job areas
│   ├── fetch.py          Polite, cached web fetching
│   ├── textutil.py       Text helpers
│   ├── templates/        Resume HTML template and LaTeX preamble
│   └── static/           The web UI: index.html, app.js, style.css, confetti
└── tests/                pytest suite with recorded API responses in fixtures/
```

## Testing

```bash
.venv/bin/pytest -q
```

The suite has 343 tests. They make no network calls and use no live model. Every web source is tested against recorded responses in `tests/fixtures/`, and model calls are faked. Each test gets its own temporary data folder, so your real database is never touched. A few PDF tests are skipped when Pango is missing.

Tests include the check required by SPEC section 12: a resume bullet containing a fact that its source item doesn't have is rejected.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| "The app is not installed yet" | Run `./install.sh`. |
| The AI model is shown as unreachable | Start Ollama (`ollama serve` or open the Ollama app), or choose a model again in **Specs → Settings**. |
| A source says it is turned off | Add its key in **Specs → Settings** or in `.env`. |
| Apply says PDFs can't be written | Install Pango: `brew install pango` (Debian/Ubuntu: `sudo apt install libpango-1.0-0 libpangoft2-1.0-0`). |
| Resumes use the plain layout | Install LaTeX: `brew install --cask basictex`, then `sudo tlmgr install geometry iftex lm hyperref` if any of those packages are missing. |
| A scanned PDF resume reads as empty | Scanned PDFs contain no text. Paste the text instead. |
| Port 8787 is taken | `JHA_PORT=8800 ./run.sh` |
| A target company finds the wrong website | Set its careers page by hand, or `skip`, under `careers_pages` in `config/sources.yaml`. |

## Out of scope

As decided in SPEC section 13: submitting applications, sending messages, a packaged executable, a Windows installer, multiple users, cloud sync, a mobile app, and scraping LinkedIn, Indeed, Handshake or Google's result pages.
