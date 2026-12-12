# Manuscript demo

A small Python and SQLite demo for submitting research papers, routing them to
reviewers, and sharing written feedback with customers. It uses only Python's
standard library.

## Run locally

From this folder, run:

```powershell
python app.py
```

Open `http://127.0.0.1:4173`. If that port is already in use, choose another:

```powershell
$env:MANUSCRIPT_PORT = "4175"
python app.py
```

## Demo accounts

All demo accounts use `demo123`:

| Role | Email |
| --- | --- |
| Customer | `customer@demo.com` |
| Health Sciences reviewer | `reviewer@demo.com` |
| Education reviewer | `reviewer.education@demo.com` |
| Admin | `admin@demo.com` |

New registrations are customer accounts. Reviewers can open assigned papers,
write feedback, and submit it for the customer to read. The payment step is
simulated and does not charge a card.

## Put it on GitHub and publish it

GitHub stores the source code, but **GitHub Pages cannot run this Python
backend** or its SQLite database. Push this folder to a GitHub repository, then
connect that repository to a host that runs Python web services.

For example, after creating an empty repository on GitHub, run these commands
in this folder and replace the remote URL with your repository URL:

```powershell
git init
git add app.py project.html README.md .gitignore
git commit -m "Add Manuscript demo"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/YOUR-REPOSITORY.git
git push -u origin main
```

On a Python web host, configure:

- Start command: `python app.py`
- `MANUSCRIPT_HOST`: `0.0.0.0`
- `MANUSCRIPT_DB_PATH`: a path on persistent storage, such as
  `/var/data/manuscript.db`

The host provides `PORT` automatically. The app reads that variable when it is
set. Attach persistent storage at the path you use for `MANUSCRIPT_DB_PATH`;
otherwise accounts, uploaded files, and submissions may disappear when the
host restarts or redeploys. The database file is intentionally excluded from
Git.

This is a demonstration app, not production authentication or payment
processing. Its demo staff accounts have public example passwords, and the
SQLite database stores uploaded papers. Do not use real credentials, payment
details, or confidential manuscripts on a public deployment.
