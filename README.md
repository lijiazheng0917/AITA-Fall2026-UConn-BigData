# AI TA

A course-specific AI teaching assistant. Students sign in with their student ID and a password, ask questions that the AI answers from your course materials (with clickable citations), and practice Python right in the browser. TAs and instructors manage the roster, budgets and materials, and read feedback and conversations, from an admin page.

Screenshots are in [`docs/screenshots/`](docs/screenshots/).

## Features

**For students**
- **Sign in** with student ID + password. The ID must be on your roster (case-insensitively). The first time they sign in, students choose their own password (at least 8 characters, stored only as a salted hash) and can change it later; staff see who has set one and can reset it. Until a student has chosen a password, anyone who knows their ID could choose it first, so ask students to sign in soon after you share the site. Ten wrong passwords lock an ID for 10 minutes.
- **Attachments**: students can attach screenshots and files to a question (paperclip, paste or drop). Images go to the model as they are, scaled down in the browser; notebooks, PDFs, Word files and text or code files are read as text. Nothing is stored: the conversation keeps only the file names.
- **Ask**: the AI retrieves relevant excerpts from the course materials before answering. Citations like [1] open the original excerpt. For homework it gives hints, not full solutions (editable in the system prompt).
  Once a homework's feedback is released, questions also draw on the student's own submission and feedback when they relate to it (for example "what did I do wrong in hw2?"), never on anyone else's work.
- **Budget**: each student has a dollar budget, and every question deducts its actual cost as reported by OpenRouter. By default students don't see the amount and only get a "usage limit reached" message if they run out. You can turn on a remaining-budget display in Settings.
- **Feedback**: a feedback form, with an option to submit anonymously.
- **Python practice**: a notebook-style editor that runs Python in the student's own browser ([Pyodide](https://pyodide.org)). It's free and puts no load on the server. A list on the left has the student's own notebooks (they can create, rename and delete them) and the course notebooks, grouped by folder. Everything is saved for the student automatically: their own notebooks, and their own copy of any course or assignment notebook they change (with "Revert to the original").
  - numpy, pandas, matplotlib, seaborn, scipy, scikit-learn, sympy, statsmodels and networkx are included.
  - Students can open your course notebooks, upload data files, and download their work as `.ipynb`.
  - "Ask the AI TA" copies a cell's code and error into the chat.

**For TAs and instructors** (sign in with the shared staff password)
- **Overview**: students, questions, spending, and OpenRouter key usage.
- **Students & budgets**: import the roster (Excel or CSV, including Canvas gradebook exports), set budgets individually or for everyone, disable or remove students.
- **Materials**: upload PDF, Jupyter notebooks, Markdown or text. Indexing (keyword + optional semantic search) runs automatically.
- **Feedback** and **Conversations**: everything students submitted and asked, with the cost of each answer.
- **Settings**: course name, model (any [OpenRouter](https://openrouter.ai/models) model), reasoning effort, embedding model, default budget, answer length, and the AI TA's system prompt.
- Staff can try the chat and practice area without using any student's budget.

## Getting started (after deploying)

1. Open the site, choose **TA / Instructor**, and sign in with the staff password.
2. In **Settings**, set the course name, model and default budget.
3. In **Students & budgets**, import the roster.
4. In **Materials**, upload your course materials. **Don't upload homework solutions, unreleased exams or grading rubrics.** A determined student may be able to get anything the AI can see out of it.
5. Click **Try the chat and practice area** and ask a few questions yourself.
6. Share the link with students.

### Roster format

An Excel (`.xlsx`) or CSV file whose first row is a header:

| Name | Student ID | Budget |
|---|---|---|
| Jane Doe | 1234567 | 2 |
| John Smith | 7654321 | |

- Separate `First Name` / `Last Name` columns also work, and so does a Canvas gradebook export (it uses `Student` and `SIS User ID`).
- The ID is whatever students type to sign in: the school ID, a NetID, or a code you assign (a code you assign is the least sensitive). Rename the sign-in box, for example to "NetID", under Settings. IDs are matched case-insensitively.
- `Budget` (USD) is optional. Students without one get the default budget from Settings.
- Re-importing updates students by ID and never deletes anyone.

## Costs

- **Hosting**: Railway's Hobby plan is $5/month, which includes $5 of usage. That's typically enough for this app.
- **AI model**: pay-as-you-go through OpenRouter. The most students can spend in total is the sum of their budgets, shown on the Overview page, plus whatever staff spend testing. Setting a spending limit on the OpenRouter API key is a good extra safeguard.
- **Python practice**: free, because it runs in students' browsers.

## Privacy

Student names, IDs, questions and feedback are stored in the app's database. Questions are also sent to the model provider through OpenRouter. In the US these are likely FERPA-protected education records, so check your institution's policy on third-party AI tools before using it with students. The sign-in page tells students that their questions are recorded.

## Deployment

The app is a single Docker container. It stores everything in one data directory, which must be on a persistent volume.

| Environment variable | Purpose |
|---|---|
| `OPENROUTER_API_KEY` | OpenRouter API key. Without it the chat runs in demo mode with sample answers. |
| `ADMIN_PASSWORD` | Password for TAs / instructors. |
| `DATA_DIR` | Where the database, materials and index live. Defaults to `/data` in the Docker image; mount a persistent volume there. |

On Railway, the setup is:
1. Create a service from this repo (it builds the `Dockerfile`).
2. Set the two variables above.
3. Attach a volume at `/data`.
4. Generate a public domain.

The Docker build downloads Pyodide and the practice-area libraries and checks every file against its published hash (`scripts/fetch_pyodide.py`). Run a single instance. Per-student answer locks, rate limits and the search index live in process memory.

## Development

```bash
./run.sh                                   # local server at http://127.0.0.1:8000
.venv/bin/python -m pytest tests/          # backend tests
.venv/bin/python tests/e2e_browser.py      # clicks through the main flows in headless Chrome (needs playwright)
```

- `app/`: backend (FastAPI + SQLite), with OpenRouter for chat and embeddings.
- `static/`: frontend (plain HTML/JS, no build step).
- `scripts/fetch_pyodide.py`: fetches the in-browser Python runtime.

Third-party front-end libraries are vendored in `static/vendor/` with their licenses: marked, DOMPurify, KaTeX, highlight.js and CodeMirror 5.
