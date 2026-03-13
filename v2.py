from dotenv import load_dotenv
import os
import sqlite3
import csv
import json
from datetime import datetime
from flask import Flask, request, redirect, url_for, render_template_string, g, send_file
from groq import Groq  # pip install groq

# Load .env file automatically
load_dotenv()

# --- CONFIG ---
DB_PATH = "submissions.db"
CSV_PATH = "data_pipeline.csv"
TEACHERS_PATH = "teachers.csv"
app = Flask(__name__)
app.secret_key = "dev_secret_for_demo_only"

# --- Groq client ---
groq_client = Groq(api_key=os.getenv("GROQ_API_KEY") or "YOUR_API_KEY_HERE")

# --- Load teacher dataset ---
def load_teachers():
    teachers = []
    with open(TEACHERS_PATH, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            skills = [s.strip().lower() for s in row["skills"].split(",")]
            teachers.append({"id": row.get("teacher_id"), "name": row["name"], "skills": skills})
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

# --- LLM feature extraction ---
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
        model="llama-3.1-8b-instant",
        messages=[{"role": "user", "content": prompt}],
        temperature=0
    )
    content = resp.choices[0].message.content
    try:
        features = json.loads(content)
    except:
        features = {"skills": [], "tools": []}
    return features

# --- Weighted teacher matching ---
def suggest_teachers(features, teachers, top_n=2, w_skill=1.0, w_tool=0.5):
    skills = set([s.lower() for s in features.get("skills", [])])
    tools = set([t.lower() for t in features.get("tools", [])])
    teacher_scores = []
    for t in teachers:
        overlap_skills = skills.intersection(t["skills"])
        overlap_tools = tools.intersection(t["skills"])
        score = w_skill * len(overlap_skills) + w_tool * len(overlap_tools)
        teacher_scores.append((score, t["name"]))
    teacher_scores.sort(reverse=True, key=lambda x: x[0])
    top = [name for score, name in teacher_scores if score > 0]
    return top[:top_n]

# --- Process submission ---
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

# --- Flask Templates ---
HOME_HTML = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Student Project Submission</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css">
</head>
<body class="bg-light">
<div class="container mt-5">
  <h1>Submit Your Project</h1>
  <form method="post" action="{{ url_for('submit') }}">
    <div class="mb-3">
      <label class="form-label">Name</label>
      <input class="form-control" type="text" name="name" required>
    </div>
    <div class="mb-3">
      <label class="form-label">Email</label>
      <input class="form-control" type="email" name="email" required>
    </div>
    <div class="mb-3">
      <label class="form-label">Project Description</label>
      <textarea class="form-control" name="description" rows="4" required></textarea>
    </div>
    <div class="mb-3">
      <label class="form-label">Tools (comma separated)</label>
      <input class="form-control" type="text" name="tools">
    </div>
    <button class="btn btn-primary" type="submit">Submit</button>
  </form>
  <hr>
  <a href="{{ url_for('dashboard') }}" class="btn btn-secondary">View Dashboard</a>
</div>
</body>
</html>
"""

RESULT_HTML = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Submission Result</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css">
</head>
<body class="bg-light">
<div class="container mt-5">
<h1>Thank you, {{ name }}</h1>
<p>Your project has been processed.</p>
<p><strong>Suggested teachers:</strong> {{ teachers }}</p>
<a href="{{ url_for('home') }}" class="btn btn-primary">Submit Another Project</a>
<a href="{{ url_for('dashboard') }}" class="btn btn-secondary">View Dashboard</a>
</div>
</body>
</html>
"""

DASHBOARD_TEMPLATE = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Student Project Dashboard</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css">
</head>
<body class="bg-light">
<div class="container mt-5">
  <h1 class="mb-4">Student Project Submissions</h1>
  <table class="table table-striped table-bordered">
    <thead class="table-dark">
      <tr>
        <th>ID</th>
        <th>Name</th>
        <th>Email</th>
        <th>Description</th>
        <th>Extracted Features</th>
        <th>Suggested Teachers</th>
        <th>Processed At</th>
      </tr>
    </thead>
    <tbody>
      {% for r in rows %}
      <tr>
        <td>{{ r['id'] }}</td>
        <td>{{ r['name'] }}</td>
        <td>{{ r['email'] }}</td>
        <td>{{ r['description'] }}</td>
        <td><pre>{{ r['features_json'] }}</pre></td>
        <td>{{ r['suggested_teachers'] }}</td>
        <td>{{ r['processed_at'] }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  <a href="{{ url_for('download_csv') }}" class="btn btn-primary">Download CSV</a>
  <a href="{{ url_for('home') }}" class="btn btn-secondary">Submit New Project</a>
</div>
</body>
</html>
"""

# --- Flask Routes ---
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

    cur.execute("SELECT suggested_teachers FROM processed_submissions WHERE id=?", (row_id,))
    suggested = cur.fetchone()["suggested_teachers"]

    return render_template_string(RESULT_HTML, name=name, teachers=suggested)

@app.route("/dashboard")
def dashboard():
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT * FROM processed_submissions")
    rows = cur.fetchall()
    return render_template_string(DASHBOARD_TEMPLATE, rows=rows)

@app.route("/download_csv")
def download_csv():
    if os.path.exists(CSV_PATH):
        return send_file(CSV_PATH, as_attachment=True)
    return "CSV not found", 404

# --- Entry point ---
if __name__ == "__main__":
    if not os.path.exists(DB_PATH):
        db = sqlite3.connect(DB_PATH)
        init_db(db)
        db.close()
    print("🚀 Flask app running at http://127.0.0.1:5000")
    app.run(debug=True)
