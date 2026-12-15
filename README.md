# AI Learning System: UConn Big Data Analytics, Fall 2026

The AI learning system of UConn's Big Data Analytics course in Fall 2026, built by the course's TA. Students sign in and find five things in one place: answers to their questions drawn from the course's own materials, the lecture slides with AI notes, their homework with feedback, a Python notebook that runs in the browser, and practice quizzes written from the course materials. Every answer says where it came from, and every source opens that place: the slide, the notebook cell, the cell of their own homework.

The course covers NumPy and pandas, machine learning, deep learning, CNNs, RNNs, GANs and LLMs, taught with slides and weekly Jupyter notebooks, with homework and exams. Nothing in the code is tied to it, though: the course name, the school and term, the site's name and a note on the Ask page (say, what the AI can and can't see) are settings, so another course can use it as it is.

Because it holds students' work, grades and questions, much of the design is about privacy: what the AI is allowed to see, who can see whose data, and what leaves the server. See [Privacy and safety](#privacy-and-safety).

## The five sections

### Ask

A chat with the course's AI TA.

- Answers come from the course materials. Before answering, the app searches the slides, notebooks and documents, and the model answers from the excerpts it finds, citing them as [1], [2].
- Each source opens where it is. A slide shows large over the conversation, with a button to go to it in Lectures. A notebook section opens in Python practice with the cell selected. The student's own homework or feedback opens in Assignments, at that cell or at the feedback.
- A question about the student's own work ("why did I lose points on HW2?") also searches their submission and its feedback. It's only ever their own, and only after the TA has released the feedback.
- For graded work, it's told to give hints rather than full solutions.
- Students can attach screenshots and files: an error message, a plot, their notebook.

### Lectures

The slides, page by page.

- Beside each slide: AI notes (what the slide shows, the idea explained, a takeaway) and a suggested question. They're written once per slide, from the slide's picture as well as its text.
- A chat about the slide on screen. Each slide starts a fresh chat; earlier ones stay under Ask.

### Assignments

Each student's own homework and exams.

- Their submitted notebook with the AI feedback, and comments beside the cells the feedback is about: ❌ needs fixing, ⚠️ partly right, 💡 tip.
- The feedback agrees with the official grades. It's written from the TA's grading spreadsheet, so every deduction is explained and full marks never get invented criticism.
- A chat about their homework. Clicking a cell makes it the subject of the next question.
- Exams show their questions and, once the staff release them, the model answers.
- Students who didn't submit see only the original handout: no feedback, no answers and no AI help on that page.

### Python practice

A notebook editor laid out like VS Code's, running real Python in the student's browser.

- NumPy, pandas, matplotlib, seaborn, scikit-learn, SciPy and more, through [Pyodide](https://pyodide.org) (CPython compiled to WebAssembly). Nothing runs on the server.
- The course notebooks with their saved outputs, and the student's own notebooks, saved automatically.
- An AI panel beside the notebook that sees the selected cell, its output or error, and the rest of the code.

### Quiz me

Practice quizzes the AI writes from the course materials, answered one question at a time.

- On one week's slides and notebooks, or on everything for the final review. The questions are new every time.
- Concepts: multiple choice, checked at once, and short answers, graded by the AI. Each answer comes with an explanation and the slide or notebook cell it's about.
- Code: "what does this print?" and "complete the code" tasks. The browser runs each question's code before the student sees it, so the right answer is what the code really prints, never the model's guess.
- After grading, students can ask follow-up questions under the feedback or request a similar ungraded problem. Each question has its own conversation, also available in Ask and in the staff conversation log. Redoing a question starts a separate discussion.
- At the end: the score, the slides to go over, and a button to redo just the missed questions. Staff see each student's quizzes, and the slides behind the questions students miss most.

Around these: a personal page (scores, homework, and what their questions have cost: "Your TA is paying for you. You're welcome!"), a feedback form that can be anonymous, and an admin page for the course staff (roster and budgets, materials, assignments and grades, conversations, quizzes, settings).

## How it works

One container: FastAPI and SQLite on the server, plain HTML and JavaScript in the browser (no build step), and one persistent volume for all data. Models are reached through [OpenRouter](https://openrouter.ai), so any model can be used, and the actual cost of every answer is recorded.

**Search.** Materials are split into pieces that remember where they are: a PDF page, a range of notebook cells, a section of a document. A question is matched against them two ways, by keywords (BM25) and by meaning (embeddings), and the two rankings are merged with reciprocal rank fusion. The best pieces go to the model, numbered. Each one carries its place on the site, which is how a citation can open a slide or a notebook cell. Every question also comes with a short list of what's on the site (the lectures, notebooks, homework and exams this student can open), so the AI can say where things are, and a question that names an exam, misspelled or not, brings in the exam's whole list of questions.

**Slides.** PDFs are rendered to images. A model reads each slide's picture and text and writes the notes and the suggested question. This happens once per slide, cached by the file's hash. The notes are added to the searchable text, so a diagram or a formula that isn't in the PDF's text can still be found.

**Feedback.** The TA uploads the submissions and the grading spreadsheets (CSV or Excel, in any layout). The app finds each student's rows, works out the rubric, and has the model write feedback that matches those grades section by section. Short comments are then placed beside the cells and checked against the feedback: if the feedback finds nothing wrong, the comments can only be tips. Students see none of it until the TA has reviewed and released it.

**Quizzes.** For each quiz the app picks a handful of pieces of the chosen slides and notebooks, spread over the files and different every time, and the model writes the questions from them as JSON, each citing the pieces it's about. The student's recent questions are listed for the model so they aren't repeated. Multiple-choice options are shuffled, and every answer is checked on the server. A code question goes to the browser first: it runs the code in a Python of its own and reports what it printed. The question is kept only if that matches what the model said; a task is kept only if its solution passes its checks and its starter code fails them.

**Python in the browser.** Pyodide runs in a Web Worker and is served by the app itself; at build time every file is checked against its published hash. Plots come back as images, and the common IPython magics work.

**Tests.** pytest for the server, and Playwright scripts that click through each page in a real browser.

## Privacy and safety

Students' questions, homework and grades are education records (in the US, likely protected by FERPA). The design answers four questions.

### What can the AI see?

Whatever a model can see, a determined student can get out of it by asking the right way. So the rule is: **never give the AI anything students mustn't see.**

- Exams, solutions and grading rubrics are never among the materials it searches. Before an exam it gets only a short scope written by the staff (format and topics), which students may read in full. It hasn't seen the exam, and says so when asked for the questions.
- Solutions the TA uploads are used only to write feedback. The chat students use never sees them.
- Telling the model to give hints rather than answers is only a soft guard. The real guard is that it has no answers to give away.

### Who can see whose data?

Every request is checked on the server against the signed-in student.

- A student only ever sees their own submissions, feedback, scores, notebooks, conversations and quizzes. When a question brings in their homework, only their own work is searched.
- Feedback, comments and exam answers stay hidden until the staff release them, and until then the AI won't discuss that work either.
- Students who didn't submit an assignment see only its handout, and its page offers them no AI help.
- Course staff can read conversations and quizzes, to see where students struggle. Feedback to the staff can be anonymous.

### What leaves the server?

- To the model provider, through OpenRouter: the question, the excerpts found for it, and, when relevant, the student's own homework. For a quiz: excerpts of the slides and notebooks, and the student's short answers to grade. No names or student IDs are added. When feedback is written from a grading spreadsheet, its ID and name columns are dropped first. (A notebook is sent as the student wrote it, so a name typed into it would go too.)
- Attached files and images are sent with the question but not stored; the conversation keeps only their names. Images are scaled down in the browser first.
- Python code never leaves the browser.
- The pages load nothing from other sites. Scripts, fonts and Pyodide are all served by the app, and the Content-Security-Policy stops a page from contacting any other site.

### Who can sign in?

- Only student IDs on the course roster. Students choose their own password the first time they sign in, and staff can reset it. Passwords are stored as salted PBKDF2-SHA256 hashes (600,000 iterations). Until a student has chosen a password, anyone who knows their ID could choose it first, so students should sign in soon after they get the link.
- Ten wrong passwords lock an ID for ten minutes, and failed sign-ins are limited per address too. The staff password is separate and checked in constant time.
- Sessions are random tokens kept on the server, in HttpOnly, SameSite cookies that are Secure over HTTPS.
- Model output and notebook HTML are sanitized (DOMPurify) before they're shown, behind strict security headers.
- Each student has a dollar budget, enforced on the server, so the course's API bill has a ceiling.

The OpenRouter key and the staff password are environment variables. This repository holds code only: no student data and no course materials, which live on the server's volume.

## Running it

One Docker container with a persistent volume at `/data`, and two environment variables, `OPENROUTER_API_KEY` and `ADMIN_PASSWORD`. Run a single instance: rate limits and the search index live in memory.

```bash
./run.sh                                # local server at http://127.0.0.1:8000 (sample answers without a key)
.venv/bin/python -m pytest tests/       # server tests
.venv/bin/python tests/e2e_browser.py   # browser tests (needs Playwright); also e2e_lectures, e2e_assignments, e2e_layout
```

Front-end libraries are vendored in `static/vendor/` with their licenses: marked, DOMPurify, KaTeX, highlight.js and CodeMirror 5. Released under the MIT License.
