"""
Simple Flask mini data-pipeline (single-file)

Features:
- Web form for student: name, email, project description, tools (comma-separated)
- Server-side validation (required fields + simple email check)
- Persists submissions to SQLite (`submissions` table)
- Synchronous "processing" step that normalizes tools, writes a processed row
  into `processed_submissions` table and appends to `data_pipeline.csv` (CSV)
- Admin endpoints to view submissions and download CSV

How to run:
1. Python 3.10+ recommended
2. Install Flask: pip install Flask
3. Run: python flask_mini_pipeline.py
4. Open http://127.0.0.1:5000/

This is intentionally simple and suitable for local demo / teaching.
"""

from flask import Flask, request, redirect, url_for, render_template_string, flash, send_file, g
import sqlite3
import os
import re
import csv
import json
from datetime import datetime

DB_PATH = "submissions.db"
CSV_PATH = "data_pipeline.csv"

app = Flask(__name__)
app.secret_key = "dev_secret_for_demo_only"  # replace with secure key in prod

# --- Templates (inline for single-file convenience) ---
HOME_HTML = """
<!doctype html>
<title>Student Project Submission</title>
<h1>Submit your mini-project</h1>
{% with messages = get_flashed_messages(with_categories=true) %}
  {% if messages %}
    <ul>
    {% for category, msg in messages %}
      <li><strong>{{ category }}:</strong> {{ msg }}</li>
    {% endfor %}
    </ul>
  {% endif %}
{% endwith %}
<form method=post action="{{ url_for('submit') }}">
  <label for="name">Name</label><br>
  <input type=text name=name id=name value="{{ request.form.get('name','') }}"><br><br>

  <label for="email">Email</label><br>
  <input type=text name=email id=email value="{{ request.form.get('email','') }}"><br><br>

  <label for="description">Project description</label><br>
  <textarea name=description id=description rows=5 cols=40>{{ request.form.get('description','') }}</textarea><br><br>

  <label for="tools">Tools (comma-separated, e.g. flask, sqlite, pandas)</label><br>
  <input type=text name=tools id=tools value="{{ request.form.get('tools','') }}"><br><br>

  <button type=submit>Submit</button>
</form>

<hr>
<a href="{{ url_for('list_submissions') }}">View submissions</a> |
<a href="{{ url_for('download_csv') }}">Download processed CSV</a>
"""

LIST_HTML = """
<!doctype html>
<title>All Submissions</title>
<h1>All submissions</h1>
<table border=1 cellpadding=6>
  <tr><th>ID</th><th>Name</th><th>Email</th><th>Description</th><th>Tools</th><th>Submitted At</th></tr>
  {% for r in rows %}
  <tr>
    <td>{{ r['id'] }}</td>
    <td>{{ r['name'] }}</td>
    <td>{{ r['email'] }}</td>
    <td>{{ r['description'] }}</td>
    <td>{{ r['tools'] }}</td>
    <td>{{ r['created_at'] }}</td>
  </tr>
  {% endfor %}
</table>
<br>
<a href="{{ url_for('home') }}">Back</a>
"""

# --- Database helpers ---

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        should_init = not os.path.exists(DB_PATH)
        db = g._database = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        if should_init:
            init_db(db)
    return db


def init_db(db):
    cur = db.cursor()
    cur.execute('''
    CREATE TABLE submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL,
        description TEXT NOT NULL,
        tools TEXT,
        created_at TEXT NOT NULL
    )
    ''')
    cur.execute('''
    CREATE TABLE processed_submissions (
        id INTEGER PRIMARY KEY,
        name TEXT,
        email TEXT,
        description TEXT,
        tools_json TEXT,
        processed_at TEXT
    )
    ''')
    db.commit()


@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

# --- Simple validators ---
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

def validate_submission(name, email, description):
    errors = []
    if not name or not name.strip():
        errors.append("Name is required")
    if not email or not EMAIL_RE.match(email):
        errors.append("A valid email is required")
    if not description or not description.strip():
        errors.append("Description is required")
    return errors

# --- Processing step ---
def process_submission_row(db, row_id):
    """Simple synchronous processing:
    - read the submission
    - normalize tools into a JSON array of trimmed lowercase names
    - insert into processed_submissions
    - append a row to CSV
    """
    cur = db.cursor()
    cur.execute("SELECT * FROM submissions WHERE id = ?", (row_id,))
    r = cur.fetchone()
    if not r:
        return False

    tools_raw = r['tools'] or ''
    tools_list = [t.strip().lower() for t in tools_raw.split(',') if t.strip()]
    tools_json = json.dumps(tools_list)
    processed_at = datetime.utcnow().isoformat() + 'Z'

    # upsert into processed_submissions (simple approach)
    cur.execute('''INSERT OR REPLACE INTO processed_submissions
                   (id, name, email, description, tools_json, processed_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                ''', (r['id'], r['name'], r['email'], r['description'], tools_json, processed_at))
    db.commit()

    # append to CSV (create if not exists)
    header = ['id', 'name', 'email', 'description', 'tools_json', 'processed_at']
    write_header = not os.path.exists(CSV_PATH)
    with open(CSV_PATH, 'a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=header)
        if write_header:
            writer.writeheader()
        writer.writerow({
            'id': r['id'],
            'name': r['name'],
            'email': r['email'],
            'description': r['description'],
            'tools_json': tools_json,
            'processed_at': processed_at
        })
    return True

# --- Routes ---
@app.route('/')
def home():
    return render_template_string(HOME_HTML)


@app.route('/submit', methods=['POST'])
def submit():
    name = request.form.get('name','').strip()
    email = request.form.get('email','').strip()
    description = request.form.get('description','').strip()
    tools = request.form.get('tools','').strip()

    errors = validate_submission(name, email, description)
    if errors:
        for e in errors:
            flash(e, 'Error')
        return redirect(url_for('home'))

    db = get_db()
    cur = db.cursor()
    created_at = datetime.utcnow().isoformat() + 'Z'
    cur.execute('''INSERT INTO submissions (name, email, description, tools, created_at)
                   VALUES (?, ?, ?, ?, ?)''', (name, email, description, tools, created_at))
    db.commit()
    new_id = cur.lastrowid

    # Synchronous processing step (quick and fine for demo) ---
    success = process_submission_row(db, new_id)
    if success:
        flash('Submission received and processed. (id: %s)' % new_id, 'Success')
    else:
        flash('Submission received but processing failed.', 'Warning')

    return redirect(url_for('home'))


@app.route('/submissions')
def list_submissions():
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT * FROM submissions ORDER BY id DESC')
    rows = cur.fetchall()
    return render_template_string(LIST_HTML, rows=rows)


@app.route('/download')
def download_csv():
    # ensure CSV exists (if not, create an empty CSV with header)
    if not os.path.exists(CSV_PATH):
        # create header but no rows
        with open(CSV_PATH, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['id','name','email','description','tools_json','processed_at'])
    return send_file(CSV_PATH, as_attachment=True)


if __name__ == '__main__':
    # Ensure DB exists before starting
    if not os.path.exists(DB_PATH):
        db = sqlite3.connect(DB_PATH)
        init_db(db)
        db.close()
    print('Starting Flask mini data-pipeline on http://127.0.0.1:5000')
    app.run(debug=True)
