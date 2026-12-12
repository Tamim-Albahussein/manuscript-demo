import base64
import binascii
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("MANUSCRIPT_DB_PATH", str(ROOT / "manuscript.db")))
MAX_FILE_SIZE = 10 * 1024 * 1024
sessions = {}


def password_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000).hex()


def init_database() -> None:
    with sqlite3.connect(DB_PATH) as database:
        database.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('customer', 'reviewer', 'admin')),
                department TEXT
            )
            """
        )
        columns = {row[1] for row in database.execute("PRAGMA table_info(users)")}
        if "department" not in columns:
            database.execute("ALTER TABLE users ADD COLUMN department TEXT")

        database.execute(
            """
            CREATE TABLE IF NOT EXISTS papers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(id),
                department TEXT NOT NULL,
                reviewer_id INTEGER REFERENCES users(id),
                file_name TEXT NOT NULL,
                file_data BLOB,
                status TEXT NOT NULL DEFAULT 'in_review',
                created_at TEXT NOT NULL,
                feedback TEXT
            )
            """
        )
        paper_columns = {row[1] for row in database.execute("PRAGMA table_info(papers)")}
        if "feedback" not in paper_columns:
            database.execute("ALTER TABLE papers ADD COLUMN feedback TEXT")

        demo_accounts = (
            ("Ahmed Rahman", "customer@demo.com", "customer", None),
            ("Dr. Leila Alshammari", "reviewer@demo.com", "reviewer", "Health Sciences"),
            ("Dr. Omar Nasser", "reviewer.education@demo.com", "reviewer", "Education"),
            ("System Administrator", "admin@demo.com", "admin", None),
        )
        for name, email, role, department in demo_accounts:
            row = database.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row:
                database.execute(
                    "UPDATE users SET role = ?, department = ? WHERE id = ?",
                    (role, department, row[0]),
                )
                continue
            salt = secrets.token_hex(16)
            database.execute(
                """
                INSERT INTO users (name, email, password_salt, password_hash, role, department)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, email, salt, password_hash("demo123", salt), role, department),
            )

        if not database.execute("SELECT 1 FROM papers LIMIT 1").fetchone():
            customer_id = database.execute(
                "SELECT id FROM users WHERE email = 'customer@demo.com'"
            ).fetchone()[0]
            health_reviewer_id = database.execute(
                "SELECT id FROM users WHERE email = 'reviewer@demo.com'"
            ).fetchone()[0]
            education_reviewer_id = database.execute(
                "SELECT id FROM users WHERE email = 'reviewer.education@demo.com'"
            ).fetchone()[0]
            samples = (
                ("Digital Health in Saudi Arabia", "Health Sciences", health_reviewer_id, "health-sample.pdf"),
                ("Machine Learning in Education", "Education", education_reviewer_id, "education-sample.pdf"),
            )
            for title, department, reviewer_id, file_name in samples:
                database.execute(
                    """
                    INSERT INTO papers (title, user_id, department, reviewer_id, file_name, status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'in_review', ?)
                    """,
                    (title, customer_id, department, reviewer_id, file_name, datetime.now(timezone.utc).isoformat()),
                )


class ManuscriptHandler(BaseHTTPRequestHandler):
    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_FILE_SIZE * 2:
            raise ValueError("Request is too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def current_user(self):
        authorization = self.headers.get("Authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        return sessions.get(token)

    def paper_payload(self, row, role: str) -> dict:
        return {
            "id": row[0],
            "title": row[1],
            "customer": row[2],
            "department": row[3],
            "reviewer": row[4],
            "fileName": row[5],
            "status": row[6],
            "createdAt": row[7],
            "hasFile": bool(row[8]),
            "feedback": row[9] if role != "customer" or row[6] == "feedback_ready" else None,
        }

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            path = "/project.html"
        if path == "/api/papers":
            user = self.current_user()
            if not user:
                self.send_json(401, {"error": "Please sign in again"})
                return
            with sqlite3.connect(DB_PATH) as database:
                if user["role"] == "admin":
                    filter_sql, params = "", ()
                elif user["role"] == "reviewer":
                    filter_sql, params = "WHERE p.reviewer_id = ?", (user["id"],)
                else:
                    filter_sql, params = "WHERE p.user_id = ?", (user["id"],)
                rows = database.execute(
                    f"""
                    SELECT p.id, p.title, customer.name, p.department, reviewer.name,
                           p.file_name, p.status, p.created_at, p.file_data IS NOT NULL, p.feedback
                    FROM papers p
                    JOIN users customer ON customer.id = p.user_id
                    LEFT JOIN users reviewer ON reviewer.id = p.reviewer_id
                    {filter_sql}
                    ORDER BY p.created_at DESC
                    """,
                    params,
                ).fetchall()
            self.send_json(200, {"papers": [self.paper_payload(row, user["role"]) for row in rows]})
            return
        if path.startswith("/api/papers/") and path.endswith("/file"):
            self.serve_paper_file(path)
            return

        file_path = (ROOT / path.lstrip("/")).resolve()
        if ROOT not in file_path.parents and file_path != ROOT:
            self.send_error(403)
            return
        if not file_path.is_file():
            self.send_error(404)
            return

        content_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css",
            ".js": "text/javascript",
            ".svg": "image/svg+xml",
        }
        body = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_types.get(file_path.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def serve_paper_file(self, path: str) -> None:
        user = self.current_user()
        if not user:
            self.send_json(401, {"error": "Please sign in again"})
            return
        try:
            paper_id = int(path[len("/api/papers/"):-len("/file")])
            with sqlite3.connect(DB_PATH) as database:
                row = database.execute(
                    """
                    SELECT file_name, file_data, user_id, reviewer_id
                    FROM papers WHERE id = ?
                    """,
                    (paper_id,),
                ).fetchone()
            if not row:
                self.send_json(404, {"error": "Paper not found"})
                return
            allowed = user["role"] == "admin" or (
                user["role"] == "reviewer" and row[3] == user["id"]
            ) or (user["role"] == "customer" and row[2] == user["id"])
            if not allowed:
                self.send_json(403, {"error": "You do not have access to this paper"})
                return
            if not row[1]:
                self.send_json(404, {"error": "This sample paper has no uploaded file"})
                return
            extension = Path(row[0]).suffix.lower()
            content_type = "application/pdf" if extension == ".pdf" else (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            )
            safe_name = Path(row[0]).name.replace('"', "_")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % safe_name)
            self.send_header("Content-Length", str(len(row[1])))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(row[1])
        except (ValueError, sqlite3.Error):
            self.send_json(400, {"error": "Unable to retrieve this paper"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path in ("/api/login", "/api/register"):
            self.handle_account(path)
            return
        if path == "/api/papers":
            self.handle_submission()
            return
        if path.startswith("/api/papers/") and path.endswith("/review"):
            self.handle_review(path)
            return
        self.send_json(404, {"error": "Endpoint not found"})

    def handle_account(self, path: str) -> None:
        try:
            data = self.read_json()
            email = str(data.get("email", "")).strip().lower()
            password = str(data.get("password", ""))
            name = str(data.get("name", "")).strip()
            if not email or "@" not in email or not password:
                self.send_json(400, {"error": "Enter a valid email address and password"})
                return
            if len(password) < 6:
                self.send_json(400, {"error": "Password must be at least 6 characters"})
                return

            with sqlite3.connect(DB_PATH) as database:
                if path == "/api/register":
                    if not name:
                        self.send_json(400, {"error": "Enter your name to create an account"})
                        return
                    if database.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                        self.send_json(409, {"error": "An account with this email already exists"})
                        return
                    salt = secrets.token_hex(16)
                    cursor = database.execute(
                        """
                        INSERT INTO users (name, email, password_salt, password_hash, role)
                        VALUES (?, ?, ?, ?, 'customer')
                        """,
                        (name, email, salt, password_hash(password, salt)),
                    )
                    row = (cursor.lastrowid, name, email, "customer", None)
                else:
                    row = database.execute(
                        "SELECT id, name, email, password_salt, password_hash, role, department FROM users WHERE email = ?",
                        (email,),
                    ).fetchone()
                    if not row or password_hash(password, row[3]) != row[4]:
                        self.send_json(401, {"error": "Invalid email or password"})
                        return
                    row = (row[0], row[1], row[2], row[5], row[6])

            token = secrets.token_urlsafe(32)
            user = {"id": row[0], "name": row[1], "email": row[2], "role": row[3], "department": row[4]}
            sessions[token] = user
            self.send_json(200, {"account": user, "token": token})
        except (json.JSONDecodeError, KeyError, sqlite3.Error, ValueError):
            self.send_json(400, {"error": "Unable to process account request"})

    def handle_submission(self) -> None:
        user = self.current_user()
        if not user:
            self.send_json(401, {"error": "Please sign in again"})
            return
        if user["role"] != "customer":
            self.send_json(403, {"error": "Only customer accounts can submit papers"})
            return
        try:
            data = self.read_json()
            title = str(data.get("title", "")).strip()
            department = str(data.get("department", "")).strip()
            file_name = str(data.get("fileName", "")).strip()
            encoded_file = str(data.get("fileData", ""))
            if not title or len(title) > 250:
                self.send_json(400, {"error": "Enter a paper title of 250 characters or fewer"})
                return
            if department not in ("Health Sciences", "Education"):
                self.send_json(400, {"error": "Choose a supported review department"})
                return
            if Path(file_name).name != file_name or Path(file_name).suffix.lower() not in (".pdf", ".docx"):
                self.send_json(400, {"error": "Choose a PDF or DOCX manuscript"})
                return
            file_data = base64.b64decode(encoded_file, validate=True)
            if not file_data or len(file_data) > MAX_FILE_SIZE:
                self.send_json(400, {"error": "Choose a file smaller than 10 MB"})
                return

            with sqlite3.connect(DB_PATH) as database:
                reviewer = database.execute(
                    "SELECT id FROM users WHERE role = 'reviewer' AND department = ?",
                    (department,),
                ).fetchone()
                if not reviewer:
                    self.send_json(400, {"error": "No reviewer is available for that department"})
                    return
                cursor = database.execute(
                    """
                    INSERT INTO papers (title, user_id, department, reviewer_id, file_name, file_data, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'in_review', ?)
                    """,
                    (title, user["id"], department, reviewer[0], file_name, file_data, datetime.now(timezone.utc).isoformat()),
                )
                paper_id = cursor.lastrowid
            self.send_json(201, {"id": paper_id, "status": "in_review"})
        except (json.JSONDecodeError, binascii.Error, sqlite3.Error, ValueError):
            self.send_json(400, {"error": "Unable to save this paper"})

    def handle_review(self, path: str) -> None:
        user = self.current_user()
        if not user:
            self.send_json(401, {"error": "Please sign in again"})
            return
        if user["role"] != "reviewer":
            self.send_json(403, {"error": "Only the assigned reviewer can submit feedback"})
            return
        try:
            data = self.read_json()
            feedback = str(data.get("feedback", "")).strip()
            if not feedback:
                self.send_json(400, {"error": "Write feedback before submitting the review"})
                return
            if len(feedback) > 5000:
                self.send_json(400, {"error": "Feedback must be 5,000 characters or fewer"})
                return
            paper_id = int(path.removeprefix("/api/papers/").removesuffix("/review"))
            with sqlite3.connect(DB_PATH) as database:
                cursor = database.execute(
                    """
                    UPDATE papers
                    SET status = 'feedback_ready', feedback = ?
                    WHERE id = ? AND reviewer_id = ? AND status = 'in_review'
                    """,
                    (feedback, paper_id, user["id"]),
                )
                if cursor.rowcount == 0:
                    self.send_json(404, {"error": "Paper not found in your review queue"})
                    return
            self.send_json(200, {"status": "feedback_ready", "feedback": feedback})
        except (json.JSONDecodeError, KeyError, ValueError, sqlite3.Error):
            self.send_json(400, {"error": "Unable to update this review"})

    def log_message(self, format: str, *args) -> None:
        print("%s - %s" % (self.address_string(), format % args))


if __name__ == "__main__":
    init_database()
    host = os.environ.get("MANUSCRIPT_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", os.environ.get("MANUSCRIPT_PORT", "4173")))
    server = ThreadingHTTPServer((host, port), ManuscriptHandler)
    print("Manuscript is running at http://127.0.0.1:%s" % port)
    server.serve_forever()
