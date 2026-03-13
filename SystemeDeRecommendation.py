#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

import os
import sqlite3
import csv
import json
from datetime import datetime
from flask import Flask, request, redirect, url_for, render_template_string, flash, send_file, g
from groq import Groq  # pip install groq

DB_PATH = "submissions.db"
CSV_PATH = "data_pipeline.csv"
TEACHERS_PATH = "teachers.csv"

app = Flask(__name__)
app.secret_key = "dev_secret_for_demo_only"  # replace in prod

# Groq client (make sure env var GROQ_API_KEY is set)
groq_client = Groq(api_key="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")

# --- Load teachers dataset ---
def load_teachers():
    teachers = []
    with open(TEACHERS_PATH, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            skills = [s.strip().lower() for s in row["skills"].split(",")]
            teachers.append({
                "id": row.get("teacher_id"),
                "name": row["name"],
                "skills": skills
            })
    return teachers

teachers = load_teachers()

# --- DB helpers ---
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
        features_json TEXT,
        suggested_teachers TEXT,
        processed_at TEXT
    )
    ''')
    db.commit()

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

# --- Call Groq LLM to extract features ---
def extract_features_with_groq(description, tools):
    prompt = f"""
    You are an assistant that extracts project features.
    Extract keywords from the following student project:

    Description: {description}
    Tools: {tools}

    Respond in JSON with this schema:
    {{
        "skills": ["keyword1", "keyword2", ...],
        "tools": ["tool1", "tool2", ...]
    }}
    """

    resp = groq_client.chat.completions.create(
        model="llama-3.1-8b-instant",  # Fast + cheap, good for structured JSON
        messages=[{"role": "user", "content": prompt}],
        temperature=0
    )

    content = resp.choices[0].message.content
    try:
        features = json.loads(content)
    except Exception:
        features = {"skills": [], "tools": []}
    return features

# --- Teacher Matching ---
def suggest_teachers(features, teachers, top_n=2):
    skills = set([s.lower() for s in features.get("skills", [])])
    tools = set([t.lower() for t in features.get("tools", [])])

    teacher_scores = []
    for t in teachers:
        overlap = skills.intersection(t["skills"]) | tools.intersection(t["skills"])
        score = len(overlap)
        teacher_scores.append((score, t["name"]))

    teacher_scores.sort(reverse=True, key=lambda x: x[0])
    return [name for _, name in teacher_scores[:top_n]]

# --- Processing step ---
def process_submission_row(db, row_id):
    cur = db.cursor()
    cur.execute("SELECT * FROM submissions WHERE id = ?", (row_id,))
    r = cur.fetchone()
    if not r:
        return False

    features = extract_features_with_groq(r["description"], r["tools"])
    suggested = suggest_teachers(features, teachers)

    processed_at = datetime.utcnow().isoformat() + "Z"
    cur.execute(
        '''INSERT OR REPLACE INTO processed_submissions
           (id, name, email, description, tools_json, features_json, suggested_teachers, processed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (r["id"], r["name"], r["email"], r["description"],
         json.dumps(features.get("tools", [])),
         json.dumps(features),
         json.dumps(suggested),
         processed_at)
    )
    db.commit()

    # Append to CSV
    header = ['id', 'name', 'email', 'description', 'features_json', 'suggested_teachers', 'processed_at']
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
            'features_json': json.dumps(features),
            'suggested_teachers': ", ".join(suggested),
            'processed_at': processed_at
        })
    return True





# --- Minimal HTML templates ---
HOME_HTML = """
<!doctype html>
<title>Student Project Submission</title>
<h1>Submit your project</h1>
<form method="post" action="{{ url_for('submit') }}">
  <label>Name</label><br>
  <input type="text" name="name"><br><br>
  <label>Email</label><br>
  <input type="text" name="email"><br><br>
  <label>Description</label><br>
  <textarea name="description"></textarea><br><br>
  <label>Tools (comma separated)</label><br>
  <input type="text" name="tools"><br><br>
  <button type="submit">Submit</button>
</form>
"""

RESULT_HTML = """
<!doctype html>
<title>Submission Result</title>
<h1>Thank you, {{ name }}</h1>
<p>Your project has been processed.</p>
<p><strong>Suggested teachers:</strong> {{ teachers }}</p>
<a href="{{ url_for('home') }}">Submit another</a>
"""

# --- Routes ---
@app.route("/")
def home():
    return render_template_string(HOME_HTML)

@app.route("/submit", methods=["POST"])
def submit():
    name = request.form["name"]
    email = request.form["email"]
    description = request.form["description"]
    tools = request.form["tools"]

    db = get_db()
    cur = db.cursor()
    created_at = datetime.utcnow().isoformat() + "Z"
    cur.execute(
        "INSERT INTO submissions (name, email, description, tools, created_at) VALUES (?, ?, ?, ?, ?)",
        (name, email, description, tools, created_at)
    )
    db.commit()
    row_id = cur.lastrowid

    process_submission_row(db, row_id)

    # Get the suggested teachers from DB
    cur.execute("SELECT suggested_teachers FROM processed_submissions WHERE id=?", (row_id,))
    suggested = cur.fetchone()["suggested_teachers"]

    return render_template_string(RESULT_HTML, name=name, teachers=suggested)

# --- Entry point ---
if __name__ == "__main__":
    if not os.path.exists(DB_PATH):
        db = sqlite3.connect(DB_PATH)
        init_db(db)
        db.close()
    print("🚀 Flask app running at http://127.0.0.1:5000")
    app.run(debug=True)
