"""Serve the manual-drawing questionnaire and store submitted answers in SQLite."""

import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sqlite3

from flask import Flask, Response, jsonify, request, url_for


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAGE = ROOT / "reports" / "FLAT_PATTERN_REVIEW.html"
DEFAULT_DB = ROOT / "output" / "manual-review" / "replies.sqlite3"
SAVE_TAG = '<meta name="review-save-endpoint" content="">'
LEGACY_CASE = "left-panel-01"
HEADINGS = {
    "hole": "孔径依据", "mark": "打标线依据", "bend": "省略折弯线的原因",
    "deduction": "展开尺寸的依据", "quantity": "人工件数的来源",
}


class ReviewOptions(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.answers = {}
        self.labels = {}
        self.case_id = None
        self.topic = None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "meta" and attributes.get("name") == "review-case-id":
            self.case_id = attributes.get("content")
        if tag == "fieldset":
            self.topic = attributes.get("data-topic")
        if tag == "input" and attributes.get("type") == "radio":
            name = attributes["name"]
            self.answers.setdefault(name, set()).add(attributes["value"])
            if self.topic:
                self.labels[name] = self.topic

    def handle_endtag(self, tag):
        if tag == "fieldset":
            self.topic = None


def initialize_database(db_path, case_id, headings):
    topics = json.dumps(list(headings.items()), ensure_ascii=False)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS replies (
                id INTEGER PRIMARY KEY,
                request_id TEXT NOT NULL UNIQUE,
                submitted_at TEXT NOT NULL,
                payload TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS review_definition (
                slot INTEGER PRIMARY KEY CHECK (slot = 1),
                case_id TEXT NOT NULL,
                topics TEXT NOT NULL
            )
        """)
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT case_id, topics FROM review_definition WHERE slot = 1").fetchone()
        if current is None:
            if case_id != LEGACY_CASE and db.execute("SELECT 1 FROM replies LIMIT 1").fetchone():
                raise ValueError("This database contains earlier replies. Select a database for this case.")
            db.execute("INSERT INTO review_definition VALUES (1, ?, ?)", (case_id, topics))
        elif current != (case_id, topics):
            raise ValueError("This database already belongs to a different case or set of questions.")


def save_reply(db_path, token, record):
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        inserted = db.execute(
            "INSERT INTO replies (request_id, submitted_at, payload) VALUES (?, ?, ?) "
            "ON CONFLICT(request_id) DO NOTHING",
            (token, datetime.now(timezone.utc).isoformat(timespec="seconds"), payload),
        ).rowcount
        receipt, stored = db.execute("SELECT id, payload FROM replies WHERE request_id = ?",
                                     (token,)).fetchone()
        if stored != payload:
            return jsonify(error="This submission ID already has different answers"), 409
    return jsonify(id=receipt), 201 if inserted else 200


def create_app(page_path, db_path):
    page = Path(page_path).read_text(encoding="utf-8")
    review_page = ReviewOptions(page)
    options = review_page.answers
    case_id = review_page.case_id if review_page.case_id is not None else LEGACY_CASE
    headings = HEADINGS if review_page.case_id is None else review_page.labels
    if (page.count(SAVE_TAG) != 1 or set(options) != set(headings)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", case_id)):
        raise ValueError("The review page is missing its save marker, valid case ID or question labels.")
    db_path = Path(db_path)
    initialize_database(db_path, case_id, headings)
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024

    @app.get("/")
    def review():
        endpoint = escape(url_for("submit"), quote=True)
        html = page.replace(SAVE_TAG, f'<meta name="review-save-endpoint" content="{endpoint}">', 1)
        return Response(html, mimetype="text/html", headers={"Cache-Control": "no-store"})

    @app.post("/api/replies")
    def submit():
        values = request.get_json(silent=True)
        if not isinstance(values, dict):
            return jsonify(error="Expected a JSON reply"), 400
        token = values.get("request_id")
        answers = values.get("answers")
        reviewer = values.get("reviewer", "")
        note = values.get("note", "")
        if (not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token)
                or not isinstance(answers, dict)
                or not isinstance(reviewer, str) or len(reviewer) > 80
                or not isinstance(note, str) or len(note) > 1500):
            return jsonify(error="Invalid reply"), 400
        if any(name not in options or not isinstance(value, str) or value not in options[name]
               for name, value in answers.items()) or (not answers and not note.strip()):
            return jsonify(error="Invalid or empty answers"), 400
        return save_reply(db_path, token, {"reviewer": reviewer.strip(), "answers": answers, "note": note.strip()})

    return app


def export_csv(db_path, output):
    def safe_cell(text):
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text

    if not Path(db_path).is_file():
        raise FileNotFoundError(f"No saved replies found at {db_path}")
    if Path(db_path).resolve() == Path(output).resolve():
        raise ValueError("The CSV and SQLite paths must differ.")
    with closing(sqlite3.connect(db_path)) as db, Path(output).open("w", encoding="utf-8-sig", newline="") as file:
        headings = HEADINGS
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'review_definition'").fetchone():
            definition = db.execute("SELECT topics FROM review_definition WHERE slot = 1").fetchone()
            if definition:
                headings = dict(json.loads(definition[0]))
        writer = csv.writer(file)
        writer.writerow(["回执", "提交时间 (UTC)", "填写人", *headings.values(), "补充说明"])
        for receipt, submitted_at, payload in db.execute("SELECT id, submitted_at, payload FROM replies ORDER BY id"):
            record = json.loads(payload)
            notes = [record["note"]]
            for name, note in record.get("question_notes", {}).items():
                question_id = name.removeprefix("question-")
                label = f"{headings[name]} [{question_id}]" if name in headings else question_id
                notes.append(f"{label}：{note}")
            texts = [record["reviewer"], *(record["answers"].get(name, "") for name in headings),
                     "\n".join(filter(None, notes))]
            writer.writerow([receipt, submitted_at, *(safe_cell(text) for text in texts)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--page", type=Path, default=DEFAULT_PAGE)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--export", type=Path, metavar="CSV")
    args = parser.parse_args()
    if args.export:
        export_csv(args.db, args.export)
    else:
        from waitress import serve

        app = create_app(args.page, args.db)
        print(f"Serving CAD review on http://{args.host}:{args.port}/, replies in {args.db}", flush=True)
        serve(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
