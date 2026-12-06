# Job Hunt Assistant: build brief

You are building a personal, single-user desktop tool that helps one person find job openings, rank them against their preferences, produce a tailored resume for each opening they pick, and find people worth cold-contacting. This brief describes the whole program. Build it milestone by milestone (section 11), stop after each milestone so the user can try it, and ask before deviating from a decision marked **Decided**.

## 1. What the program does

On first run it collects the user's preferences, example job descriptions, and master resume, scores and structures them, and saves everything locally. On every later run it opens on the Today page, which shows only the labor statistics and news (the user's target companies, then OPT, CPT and immigration), and waits. **Nothing is searched and no model is loaded at start. Decided:** the searches use a lot of memory, so the user starts each one with a button: **Search jobs**, **Search people**, or **Find a friend**. A search finds new job openings or new people to contact and shows the user only what they have not seen before. Each opening gets one of three choices: Apply, Unsure, or Discard. Unsure openings wait in a local bucket and are rechecked by the first job search of each session; openings left without a choice are discarded at exit after a warning. When the user chooses Apply, the program outputs a resume for the opening plus the link to the job posting. Strong matches get a freshly tailored resume that the user can edit interactively; weak matches reuse the closest resume already saved.

The program never submits applications and never sends messages. Its outputs are a resume file, a job link, and drafted outreach text the user sends themselves.

## 2. Ground rules

- **Local first. Decided.** All user data lives on the user's machine in one SQLite database plus a folder of generated resume files. Nothing is uploaded except the specific text sent to a search API or a hosted LLM when the user has chosen one.
- **Never invent experience.** Every line in a generated resume must trace back to a specific item in the master resume. The LLM may select, reorder, merge, and reword; it may not add employers, titles, dates, degrees, skills, or numbers that are not in the master resume. Enforce this in code (see 8.2), not only in the prompt.
- **Polite fetching.** Respect robots.txt, identify with a generic user agent, cache every fetched page, and rate limit to about one request per second per site.
- **No LinkedIn, Indeed, or Handshake scraping, and no scraping of Google's result pages. Decided.** Use the sources in section 6.
- **Secrets** go in a `.env` file that is git-ignored. Ship a `.env.example`.
- **Verify external APIs against their current documentation** before coding against them. Field names in this brief are from memory and may be out of date.

## 3. Recommended stack

Python 3.11+, SQLite, FastAPI serving a small local web UI in the browser (the resume editor needs a real UI). Resumes are stored as structured JSON. The PDF is typeset with LaTeX when it is installed (the look lives in `app/templates/resume_preamble.tex`), and rendered through an HTML template otherwise; `page.engine` in `tailoring.yaml` chooses. The LLM never writes LaTeX: it chooses and rewords lines, and code typesets them, so every printed line still traces to its source item. Local embeddings via `sentence-transformers`. You may substitute equivalents if you explain why first.

### 3.2 Installer script

Ship one shell script, `install.sh`, for macOS (keep Linux working where it is free to do so). It only bootstraps; model selection and download happen inside the app (4.3). It must be safe to run repeatedly, and every step must print what it is doing in plain language.

1. Check for Python 3.11+ and stop with clear instructions if missing.
2. Check whether Ollama is installed. If not, explain what it is and ask before installing it (Homebrew if present, otherwise point to Ollama's official download). If the user declines, continue; the app will offer hosted options only.
3. Create the Python virtual environment and install dependencies.
4. Create `.env` from `.env.example` if it does not exist. Never overwrite an existing one.
5. Start Ollama if it is installed and not running.
6. Launch the app and open it in the browser.

Step 1 also checks for `curl`, which `run.sh` uses. Step 3 also checks two optional system pieces and offers to install each through Homebrew: Pango (the library the HTML-to-PDF writer needs) and LaTeX (BasicTeX is enough), including the four LaTeX packages the resume template uses. The app runs without either; it explains what is missing when a resume is requested.

Also ship `run.sh`, which does only steps 5 and 6, for everyday use. Do not build a packaged executable; that is out of scope (section 13).

### 3.1 Screen layout

The program looks like a simple website with two clearly separated regions.

- **Main page (left, most of the width):** what the user came for. It shows one of four pages.
  - **Today (the boot view):** labor statistics and news, nothing else. The labor statistics panel (hires in the user's industry for the latest published month, the change since the previous figure, a small 12-month trend, and the dates of the last and next weekly check; see section 10), and two news panels, **News about your target companies** and **OPT, CPT and immigration news** (section 10.2). This page refreshes at most once a day, the first time it is opened that day. It has no search buttons.
  - **Jobs:** everything about openings, in four sub-tabs. *Openings* has the **Search jobs** button, the search progress card with **Stop search** (ends the run before its next request and keeps everything found), the market count (section 10, step 1), the two lists "Jobs you qualify for" and "Jobs asking for more than you have" (section 7.2) ranked by score, and a box to score a pasted job. *Unsure bucket*, *Resume library*, and *History* (every stored job with the user's choice) are the other three.
  - **People:** everything in the People Module. The **Search people** and **Find a friend** buttons, the progress card, the list of people at target companies, and the list of friends (section 10.1). Two sub-tabs: *New* and *Everyone found*.
  - **Specs:** the editor in section 5.1, with **Settings** (LLM provider and the keys for online sources) as its last tab.

  Every row is clickable. Clicking a job opens its detail in the main page: description, score breakdown, link to the posting, and the Apply / Unsure / Discard buttons (which also appear on the row itself). Clicking a person opens their summary, source links, confidence, and the message box. Only one search runs at a time, and results appear as they arrive with a visible progress indicator.
- **Side panel (right, narrow, always visible):** **Today** at the top as the home page, then exactly three options: **Jobs**, **People**, and **Specs**. Below them the recently opened tabs, and at the bottom "I got the job!" and Quit.
- **Tabs, in the side panel under the options:** a "Recently opened" list that works like editor tabs. Every job, person, or resume the user opens becomes a tab (newest first, eight at most). Clicking a tab returns to that page; its × closes it; the tab for the page on screen is highlighted. The list is kept in the browser between visits, and a tab whose page no longer exists closes itself with a short message.

Give the two regions visibly different backgrounds or a clear dividing border. The side panel never scrolls away. On a narrow window the side panel may collapse to icons but stays on the right.

## 4. Two swappable providers

Both sit behind a small interface so the user can switch in a settings file without code changes.

### 4.1 LLM provider. Decided: local by default, hosted optional.

Implement two adapters; together they cover every option the user can choose in 4.3.

- **OpenAI-compatible adapter:** takes a base URL, an optional API key, and a model name. This one adapter serves local models through Ollama or LM Studio, and hosted services that accept the same request format (OpenAI, Google Gemini, Mistral, Groq, OpenRouter, Together, and others).
- **Anthropic adapter:** for Claude, whose API uses a different format.

Interface: `complete(system, prompt, json_schema=None) -> str | dict`. All extraction calls request JSON matching a schema, validate it, and retry once on failure. Small local models are weaker at rewriting, so the code-level checks in 8.2 matter most on the local path.

### 4.2 Search provider

Interface: `search(query, n=10) -> list[{title, url, snippet}]`. Implement Brave Search API first; leave Serper and SerpAPI as stubs with the same shape. Do not use Google's Custom Search JSON API: it is closed to new customers and shuts down on January 1, 2027.

### 4.3 Choosing the LLM on first boot

This is the first step of first-run setup, before any resume or preference intake, because the intake itself needs an LLM. The same screen opens later from Settings in the side panel; switching never affects saved data.

**Options shown**

1. **Local, recommended for this machine.** One model chosen from the machine's memory. Preselected, so a user who presses Continue gets this.
2. **Local, smaller and faster.** A lighter model, with weaker resume rewording.
3. **Local, already installed.** Every model Ollama already has on the machine, listed automatically; no download needed.
4. **Hosted, preset.** Claude, OpenAI, and Gemini; the user picks the service and pastes an API key. The services live in `models.yaml` under `hosted`. A **Load the model list** button asks the chosen service which models it offers, so a model name never has to be typed or kept up to date by hand; Claude also ships with a default.
5. **Hosted, custom.** The user enters a base URL, an API key, and a model name. This covers OpenRouter and any other OpenAI-compatible service.

**What each option displays:** download size (local) or "no download" (hosted), whether data leaves the machine, cost ("free" or "billed by the provider to your own account"), and a rough quality label. Every hosted option states plainly that resume text is sent off the machine and that use costs money.

**Rules**

- **Model list lives in a config file** (`models.yaml`): name, Ollama tag, minimum memory, download size, quality label. Never hard-code models. Choose the initial entries from Ollama's current library at build time and verify each tag exists; do not rely on memory for model names.
- **Grey out what will not run.** Read the machine's memory; show models that need more as unavailable, with the reason.
- **Ask before downloading**, showing the size. Download through Ollama's API and show a real progress bar. Downloads must resume or restart cleanly if interrupted.
- **Test before committing.** After a choice, send one short test that requires JSON matching a schema. Show the answer and how long it took. If the output fails the schema twice, reject the option with a plain explanation and return to the list. If it passes but is slow, say so and let the user decide.
- **Embedding model is not a choice.** Install the small `sentence-transformers` model silently alongside whichever option is picked, with progress shown.
- **Keys:** store API keys in the operating system keychain (the `keyring` library), never in the database, logs, or exported files.
- **Health check on every boot:** if the chosen provider is unreachable (Ollama not running, model deleted, key rejected), say so on the main page with a button that fixes it or reopens this screen. Job discovery that needs no LLM still runs.

## 5. Inputs collected on first run

First run begins with the LLM choice (4.3). Then, if they are missing, ask for the free API keys the online steps need (search provider, Adzuna), with a link to each sign-up page; the user can skip a key and that source is simply turned off. Three more keys are offered under "Optional keys" and are never needed: SerpAPI (Google's jobs panel), a GitHub token (more profile lookups per hour), and a Bureau of Labor Statistics key (more requests per day). Then collect:

1. **Preferences**, each a ranked list (first item is most preferred):
   - Job areas (for example: NYC, Jersey, LA, Texas)
   - Job titles
   - Target companies
   - Threshold income (a single number)
2. **Example job descriptions** the user considers ideal, pasted in or loaded from files. These form the reference set for relevance scoring.
3. **Master resume** (PDF, DOCX, or pasted text): experience, skills (technical, languages, professional), contact information, education, certifications.

The LLM parses the master resume into the structure in section 9 and shows it to the user for correction before saving. The user can edit any of this later (5.1).

### 5.1 Editing specs

The program never interrupts boot with questions. Instead, an **Edit specs** button in the side panel (section 3.1) is available at all times and opens an editor for everything collected on first run:

- **Preferences:** add, remove, and reorder job areas, job titles, and target companies; change the threshold income.
- **Example job descriptions:** add or remove.
- **Master resume:** edit any item, or add a new experience by typing or pasting it in plain language. The LLM turns it into `resume_items` (a role with bullets, or a new skill, certification, or education entry), shows the result for correction, and saves it only after the user confirms.
- **Example resumes:** add or remove resumes whose writing the user wants theirs to sound like, as PDF, DOCX, or text files (several at once) or pasted text. They are style references only, never a source of facts (8.2).

- **Qualifications:** the education level and years of experience the app read from the resume, with the option to set either by hand (section 7.2).
- **Labor industry:** the industry whose hires the Today page shows (section 10, step 2).

When preferences or example descriptions change, rescore every stored job that is not discarded and refresh the main page, and use the new specs for the next discovery run. Offer a "search again now" button (a job search) so the user does not have to restart. New resume items are available to tailoring immediately.

### 5.2 "I got the job!" button

Keep a button labeled "I got the job!" in the side panel, visible on every screen. Pressing it fills the screen with a confetti animation and shows "Congratulations!" in large text. After the confetti, offer an optional one-click choice of which applied-to opening it was, and set that job's status to `hired`. The user can dismiss this without choosing. Use a small confetti library such as `canvas-confetti` rather than writing the animation by hand.

## 6. Finding job openings

Run all sources, then merge.

1. **Adzuna API** for broad discovery by title and area. Its descriptions are truncated snippets, so follow the posting link to fetch full text. The run does this automatically for the best few new results (`full_text_top_n` in `sources.yaml`). Every other Adzuna job keeps its snippet until the user opens it and presses **Fetch the full posting** in the job details, which reads the posting page, keeps only the description itself (the page's schema.org JobPosting data, or Adzuna's `adp-body` section), saves it, and rescores the job. If the page cannot be read, the same card explains why and offers a box to paste the text. Some salaries are Adzuna's estimates, not the employer's figure; store a `salary_is_estimated` flag.
2. **Google's jobs panel through SerpAPI** (optional, only if a SerpAPI key is present). SerpAPI does the reading; the app never opens a Google page. Each posting links to the employer's or job board's own page when one is offered that the app may read, never to LinkedIn or Indeed. Salaries arrive as free text and are left out rather than guessed. `google_jobs` in `sources.yaml` limits how many searches a run spends.
3. **Target companies, checked directly.** A company whose name leads web search to a different business can be given its careers page by hand, or set to `skip`, under `careers_pages` in `sources.yaml` ("Alphabet" ships as `skip`: the search finds an unrelated leasing company, and Google's own careers site is on a domain this app never reads). For each other company, find its careers page once using the search provider, detect whether it runs on Greenhouse, Lever, or Ashby, and cache the result. On every run, read the public JSON feed for those systems. For any other careers page, fetch it and have the LLM extract the listings.
4. **Fallback search** `"<company>" "<job title>" careers` for target companies where step 3 found nothing. Treat these results as possibly stale and as possibly not job postings at all: a web search returns articles, job-list pages, and personal sites as readily as postings. Keep a result only if all of these hold: the page loads now; it is one job posting (the LLM judges this when available, otherwise the headline is screened for list and article wording, and known job-list sites in `sources.yaml` are skipped); it belongs to the target company (the company the LLM read from the page, otherwise the headline or web address must name it); its job title has embedding similarity of at least 0.6 to the wanted title; and its text has embedding similarity of at least 0.35 to the example descriptions. Both thresholds live in `sources.yaml`. The embedding made for that last check is passed along with the posting and stored as the job's embedding, so each accepted page is embedded once. It is reused only when it was made from the same words as the stored description; otherwise the description is embedded again.

**Deduplicate** on normalized company + normalized title + location, keeping the record with the fullest description and preferring the employer's own link. Title normalization keeps every word and keeps C, C++, and C# apart. A posting with no company name is merged only with one whose description starts the same.

## 7. Scoring a job

Every score is 0 to 1000. All constants live in a config file.

- **Rank points:** the first item in a ranked list is worth 1000, each following item 100 less, with a floor of 100.
- **Location:** for each preferred area, take its rank points minus one point per mile between the job and that area's center. Use the highest result, floor 0. Fully remote jobs score as the user's top area unless the user says otherwise.
- **Company:** rank points if the company is on the target list, otherwise 0. Names are compared as word tokens, not by embedding similarity: the target's words must appear together in the posting's company name ("Samsung" matches "Samsung Electronics America"; "Apple" does not match "Applebee's"). Names that share no words ("Alphabet" and "Google") are linked in `config/aliases.yaml`, which the user can edit.
- **Title:** embed the job title and each preferred title. Score = highest (similarity × that title's rank points).
- **Description relevance:** embedding similarity between the job description and the example job descriptions, scaled to 0 to 1000. During first-run setup the LLM also extracts the key phrases from the example descriptions and gives each an importance weight; show these to the user and use the weighted phrase overlap as half of this score.
- **Income:** 1000 at or above the threshold, falling linearly to 0 at half the threshold. Missing salary scores 500 and is labeled "salary not listed". Estimated salaries are labeled as estimates.
- **Total:** weighted average of the five, equal weights by default.

Show the per-component breakdown next to every job so the user can see why it ranked where it did.

## 7.2 Do you qualify?

Separate from the score. Three things are read in code, not by the LLM, from the master resume and from each posting: education level, years of experience, and skills. Only what a posting requires counts; lines under "Preferred", "Nice to have", or "is a plus" are left out. Each category gets a match from 0 to 1 and the weighted sum (weights and the cut-off live in `qualifications.yaml`) decides which of the two Today lists the opening appears in. A job asking for more shows exactly what it asks for beyond the resume, and the user can still apply. A job that still holds only Adzuna's snippet is labeled "requirements not read yet". Every change in Edit specs rechecks every stored job and reports what moved.

## 7.1 Three choices per opening

Every job opening shown to the user has three buttons next to it: **Apply**, **Unsure**, and **Discard**.

- **Apply** starts section 8 for that job and sets its status to `apply`.
- **Unsure** moves the job to the Unsure bucket: status `unsure`, stored locally with its full description, score, and link. Nothing else happens yet.
- **Discard** sets status `discarded`. The job is never shown again, and its deduplication key is kept so the same posting cannot resurface from another source.

**Unsure bucket.** The bucket has its own view, listed separately from the day's new openings, and each job in it keeps the same three buttons. At the start of the first job search of each session, recheck every job in the bucket: confirm it is still in the company's feed, or that its posting page still loads and still shows the job. Record `last_checked` and an `availability` of `open`, `not_found`, or `unconfirmed` (an Adzuna job that a fresh search did not return, which can happen while it is still open). For a job that is `not_found`, keep it in the bucket, label it "could not find this posting", and suggest a manual search by showing a ready-made search query and a link to the company's careers page. Never remove a bucketed job automatically; a failed check may be a temporary site problem.

**Undecided openings at exit.** The UI has a Quit button. When the user quits while any opening shown this session still has no choice, show a warning before shutting down: "N openings have no choice and will be discarded", with **Review** (go back to the list) and **Exit anyway** (set them all to `discarded`, then shut down). Also attach a browser leave-page warning for the same condition. If the program stops without the warning having been shown and answered (crash, closed tab, power loss), do not discard anything: carry those openings over as undecided on the next boot.

## 8. Applying to an opening

When the user presses Apply on a job, compare its total to the highest total among that day's openings.

### 8.1 Below 30% of the day's top score: reuse

Choose the saved tailored resume whose target job is most similar (by embedding) to this one. If none exist, use the master resume rendered as is. Output the resume file and the job link.

### 8.2 At or above 30%: Resume Massager

1. **Allocate.** The LLM reads the job description and marks which master-resume items matter for it, returning item ids with a relevance score and a one-line reason.
2. **Filter and organize.** Build a draft: choose items to fit one page, order sections and bullets by relevance, and reword bullets toward the job's language. Each output bullet carries the id of its source item. If the user saved example resumes (5.1), the reword prompt also gets up to 16 bullets taken from them, spread across the examples and kept to about 2,400 characters so a small local model can still handle the prompt. The LLM is told to copy their tone, structure, length, and verb choice, and never a fact, number, tool, employer, or result. The check in step 3 enforces this whatever the prompt says.
3. **Validate in code.** Reject any bullet with no source id, and flag any bullet containing a number, employer, tool, or credential that does not appear in its source item. Flagged bullets revert to the original wording.
4. **Interactive edit.** Show the rendered resume in the browser. Each line is a clickable box. Clicking opens that line for editing, with the original master wording visible and a button to ask the LLM for alternatives (which also follow the style of the example resumes). The user can also reorder, hide, or restore lines. The preview updates live.
5. **Remember fixes.** Save each user edit as (source item id, LLM wording, user's wording, job title, date). In later tailoring, pass the user's past edits for the same source item, plus a short list of their most recent edits overall, to the LLM as preferred wording. If the user edits the same item the same way twice, offer to update the master resume.
6. **Output.** Save the PDF and its JSON to the resume library, linked to the job. Show the file and the job link.

The job's page and the resume library both offer **Generate new resume**, which tailors again from scratch after a confirmation, and **Edit**, which opens the interactive editor. A tailored resume is trimmed, least relevant lines first, to fit `page.max_pages` in `tailoring.yaml`. With few years in the target field the resume leads with education and projects.

## 9. Data model (SQLite)

- `preferences`: kind (area, title, company, income), value, rank, plus latitude and longitude for areas
- `example_descriptions`: text, embedding
- `example_resumes`: name (the file name, or the first line of pasted text), text, created
- `key_phrases`: phrase, importance weight
- `resume_items`: id, section (experience, skill, education, certification, contact), parent id (a bullet belongs to a role), text, structured fields (employer, title, dates), tags
- `jobs`: source, company, title, location, salary min and max, salary_is_estimated, description, full_text (the whole posting has been read), url, embedding, component scores, total, qualification result, first_seen, shown_to_user, status (new, apply, unsure, discarded, hired), availability (open, not_found, unconfirmed), last_checked, and the resume given for it (id, how it was chosen, a one-line note)
- `companies`: name, careers url, feed type, team page url, last checked
- `people`: name, title, company, source urls, extracted summary, contact info found, confidence, details (experience and qualifications from their page, what the second page confirmed, the user's notes, and which fields the user edited), kind (contact or friend), category for friends (has_job, looking, other), first_seen, fetched_at, shown_to_user; one row per name and company
- `outreach_drafts`: person id, channel, text
- `tailored_resumes`: job id, JSON content, pdf path, embedding of the target job, created
- `edit_memory`: the fields listed in 8.2 step 5
- `page_cache`: url, fetched at, content
- `news`: company or topic name, kind (company or topic), title, url, source, outlet, snippet, published, age, fetched_on
- `labor_stats`: series id, period, value, fetched at, superseded (true for older values of a revised period)
- `app_state`: first boot date, chosen labor industry and the LLM's suggestion, last labor check date and what it changed, the market count of each run, which companies were last searched for people, chosen LLM option (adapter, base URL, model name; never the key)

## 10. People Module

The market count is recorded by each job search and the labor statistics are checked when the Today page opens. Finding people (step 3) runs only when the user presses **Search people** on the People page, because it is the step that leans hardest on the LLM. Limits live in `people.yaml`: each press looks at a few target companies, those never looked at first in rank order, then the ones looked at longest ago, so repeated presses work through the list.

1. **Market count.** Report how many open postings matched the target titles today, and how that compares to previous runs. Shown as one line on the Today page; one count is kept per day.
2. **Labor statistics.** Show how many people were hired in the user's field, on the main page (section 3.1).
   - **Source:** the Bureau of Labor Statistics public API (JOLTS survey), hires series (and separations alongside it), national, seasonally adjusted, in thousands of people. No key is needed. The industry list and series ids live in `labor.yaml`. This data is by industry, not by job title or description, so on first boot have the LLM suggest the industry that best matches the user's target jobs and let the user confirm it. Because boot never interrupts with questions (5.1) and never loads the LLM unasked, the panel shows an industry picker with an **Ask the LLM to suggest one** button and a Confirm button, and shows figures once the user confirms. The LLM may only pick from the list. Let the user change it later in Edit specs.
   - **First boot:** fetch the most recent month available and the 12 months before it, and store them locally in `labor_stats` with the fetch date.
   - **Which month:** the Bureau publishes each month's figure roughly two months later, so "this month" is never available. Always show the latest published month and label it with that month's name, for example "Hires, September 2026".
   - **Weekly check:** record the first-boot date. The check is one small request with no LLM, made when the Today page opens (so never more than once a day). Recheck on the first boot on or after each 7-day mark from that date (day 7, 14, 21, and so on); if several marks were missed, check once. Do not check on other boots; use the stored data.
   - **On a check:** compare the fetched figures to the stored ones. A change means either a new month was published or an earlier month was revised. Store the new figures, keep the old ones as history, and show what changed ("new month: October 2026, 5.4M, up 2% from September" or "September revised from 5.3M to 5.2M"). If nothing changed, show "no change since last check" with the date of the last check and the next one. If the check fails, keep showing the stored figures, say so, and try again on the next boot.
3. **Find people who hold the job.**
   - Look for the company's team page: try `/team`, `/about`, `/people`, `/about-us`, then fall back to the search provider. Cache the URL.
   - Have the LLM extract name, title, and links for people whose title is close to a target title.
   - Code keeps only names and titles that are literally on the page, and only people whose title has embedding similarity of at least 0.5 to a target title. A team page found by search must be on the company's own site when that site is known.
   - For large companies with no team page, ask GitHub's official people search for the company name and each of the first two target titles (the full title, then its last word if nobody matches). Titles lower in the list are not searched here, so their order decides who can be found this way. (A web search restricted to github.com returns repositories and job lists, not profiles.) Keep a profile only if it names the company itself.
   - For each person, search name + company to find their GitHub profile or personal site. Read GitHub through its official API. Fetch personal sites and have the LLM extract experience, qualifications, and any contact details the person published.
   - A GitHub profile counts only if its name matches the person's. A personal site counts only if it names the person.
   - Keep a person only if a second page confirms the company or title. Store a confidence level and every source URL. Confidence is **high** when two separate pages agree (GitHub and a personal site) and **medium** when one does. A title taken from the search rather than from the person's page is labeled "title not confirmed".
   - Contact details are kept only if they are literally on the page: an email address that appears in it (never a generic one such as info@), a phone number whose digits appear in it, a contact form link that is one of its links. Experience lines the LLM returns are kept only if their words are on the page.
4. **Contact.** If an email or contact form was found, have the LLM draft a short, specific message that references something real from the person's page and the user's own background. If only a phone number was found, show the number with no draft. If nothing was found, list the person without a contact method. The draft is built from the person's page and the user's master resume, is kept under the word limit in `people.yaml`, and is dropped if it contains a bracketed placeholder. The page shows it with a Copy button and a reminder to check and reword it.
5. **Show only new results:** people and job openings where `shown_to_user` is false, then mark them shown. Keep a history view.

Team pages are often out of date, so label each person with the date their page was fetched.

### 10.2 News

Two panels on the Today page, under the labor statistics.

- **News about your target companies:** for the user's highest-ranked target companies (eight by default), up to three recent headlines each.
- **OPT, CPT and immigration news:** three topics, up to five headlines each. Topics live in `sources.yaml` and can be changed there. OPT and CPT look back a month, because stories about them are rare; immigration looks back a week.

Each headline shows the outlet, how old the story is, a one-line summary, and a link to the publisher's page.

- **Outlets tried first, for every section:** The Wall Street Journal, NPR, Associated Press, CNN, Fox, and MSNBC (renamed MS NOW, at ms.now). Headlines are taken from each outlet in turn so one cannot fill a section. When those outlets have fewer headlines than wanted, other sources fill the rest (one more search for that company or topic); this can be switched off.
- **The Wall Street Journal is headline only.** The search provider carries none of its stories, so its headlines come from the Journal's own public headline feeds. Only the headline and link are kept, never a summary.
- **Source for the rest:** the search provider's news search (Brave), restricted to the outlets' sites. No LLM is used and the articles themselves are never fetched.
- **Once a day:** headlines are stored locally and fetched again at most once a day, the first time the Today page is opened that day, in the background. Opening the page again the same day makes no request. If nothing at all could be fetched, the previous headlines stay on screen with a note, and the next opening tries again.
- **Kept only if relevant.** A company headline must name the company (or one of its other names in `aliases.yaml`) as whole words. A topic headline must contain one of the topic's strong phrases ("Optional Practical Training"), or its abbreviation in capitals together with a context word (OPT with visa, F-1, students, and so on), so "opt out" and medical "CPT codes" are not matched. Links must be ordinary web addresses, sites this app never reads are left out, and a headline carried by a second site is shown once.
- **Limits** live under `news` in `sources.yaml`. Without a search key the panels say so.

**Editing after your own research.** Every person's page has **Edit details**: job title, company, email, phone, contact form link, GitHub link, personal site link, and free notes. Each field is checked (an email must look like one, links must be full http or https addresses) and an empty box removes that detail. Edited fields are marked "edited by you" and are never overwritten when a later search finds the person again. The message is always an editable box with **Save message**, **Copy message**, and **Draft a message with the LLM**, which writes a fresh draft from the saved details and notes even when the person published no contact method. A message the user has rewritten is kept as theirs.

### 10.1 Find a friend

A button on the People page. It looks for people whose background is like the user's, wherever they work. Nobody is contacted.

- **Schools near you.** "Your school" also covers universities and colleges near the user. The app looks them up on OpenStreetMap (Nominatim) within `nearby_school_miles` of each preferred area and of each school on the resume, keeps only places tagged as a university or college, leaves out the user's own schools, and ranks the rest by OpenStreetMap's importance, then distance (`max_nearby_schools`). The map misses some large schools, so more can be named by hand under `nearby_schools`. A profile that names one of them counts as "school near you", with the distance when it is known; the user's own school still counts as "same school".
- **GitHub searches** are built from the master resume and preferences: the first target title, the first school (shortened to the name people write, such as "Columbia University"), the nearby schools, GitHub's `location:` filter for the preferred areas, "open to work" and "looking for" with the title's last word, and the field of study. Each has a wider fallback for when GitHub finds nobody, and the kinds are interleaved so the query limit keeps some of each. Words with symbols (C++, C#) are never sent, because GitHub finds nothing for them. Real requests are spaced to stay inside GitHub's limit of about ten searches a minute, and results are taken from each search in turn so one kind of person cannot use up the profile limit (`friends` in `people.yaml`).
- **Web search** (only with a search key): a few searches for the target title with the user's school, the nearby schools, and the preferred areas (`max_web_queries`). GitHub profile and `github.io` addresses join the GitHub results. Other pages that may be a personal site (not a job board, blocked site, or a site in `not_personal_sites`) are read by the LLM, which must return one person's name as written on the page. Their headline, schools, city, summary, experience, and qualifications are kept only if they are on the page, and an email only if the page shows it. A site that links to a GitHub profile with the same name gets that profile too.
- **Who is kept:** a profile with a real name that shares something with the user: the same school or a school near them, a skill from the resume, the same field of study, or a bio that states one of the target titles. The user's own profile is left out. A profile whose location is within `nearby_school_miles` of an area or school also gets "lives near …", but location alone never qualifies a person.
- **Second page,** as in Search people: for each person kept, the app looks for their own website (the blog on their GitHub profile, or one web search for their name, `max_web_lookups`) and reads it as Search people does (`max_site_reads`). When the site names them, its experience, qualifications, and published contact details are added and their confidence rises from low to medium. Without the LLM the site is still checked for their name and published email; `use_llm: false` turns LLM reading off.
- **Three groups.** *Has the job you want* (a phrase in the bio has embedding similarity of at least 0.6 to a target title): listed first and highlighted. *Looking for work* (the bio says so, or the profile is marked hireable with no company). *Works in another field* (everyone else who shares something). A person who has the job and is also looking stays highlighted and carries both labels.
- **Shown** in their own list on the People page, "Friends: people with a background like yours", with what each has in common. They are stored as kind `friend`, low confidence unless a second page confirmed them, and appear in History with everyone else. Their pages work like any other person's, including Edit details and the message box.

## 11. Milestones

Each one should end with something the user can run.

1. **Setup and scoring.** The installer and run scripts (3.2), the LLM choice screen with local options and hosted custom (4.3), first-run intake, resume parsing with user correction, preference storage, the scoring functions with unit tests. Also the page layout with main page and side panel (3.1), the Edit specs editor (5.1), and the "I got the job!" button (5.2). Done when a pasted job description gets a score with a visible breakdown, changing a preference in Edit specs changes that score, and the button shows confetti.
2. **Job discovery.** Adzuna, direct company feeds, fallback search, deduplication, seen tracking, the Apply / Unsure / Discard buttons, the Unsure bucket with its boot-time recheck, and the exit warning (7.1). Done when a run lists today's new openings ranked by score, an Unsure job reappears in the bucket on the next boot and has its availability checked by that session's first job search, and quitting with undecided openings shows the warning.
3. **Resume tailoring.** Allocation, draft, code validation, PDF rendering, the 30% rule, the resume library. Done when picking a job yields a PDF and a link.
4. **Interactive editor and edit memory.** Done when an edit made on one resume shows up as preferred wording on the next.
5. **People Module.** Done when a run lists new people with sources, confidence, and drafts where contact info exists.

**Status:** all five milestones are built.

## 12. Testing

Unit test all scoring and validation logic. Test every network source against recorded responses saved in the repo; no test may touch the live network or a live LLM. Include a test proving that a resume bullet containing a fact absent from its source item is rejected.

## 13. Out of scope

Submitting applications, sending messages, a packaged or signed executable, a Windows installer, multiple users, cloud sync, a mobile app, and any scraping of LinkedIn, Indeed, Handshake, or Google's result pages.
