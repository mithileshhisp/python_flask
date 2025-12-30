from flask import Flask, Response, stream_with_context, jsonify
from flask_cors import CORS
import logging, threading, queue, time, sqlite3
from datetime import datetime

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

log_queue = queue.Queue()
DB = "logs.db"

def init_db():
    conn = sqlite3.connect(DB)
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS job (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        start_time TEXT,
        end_time TEXT,
        status TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        timestamp TEXT,
        level TEXT,
        message TEXT,
        FOREIGN KEY(job_id) REFERENCES job(id)
    )
    """)

    conn.commit()
    conn.close()





# ---------------- DB helpers ----------------
def db():
    return sqlite3.connect(DB, check_same_thread=False)

def create_job():
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO job (start_time, status) VALUES (?, ?)",
        (datetime.now().isoformat(), "RUNNING")
    )
    conn.commit()
    job_id = cur.lastrowid
    conn.close()
    return job_id

def finish_job(job_id, status):
    conn = db()
    conn.execute(
        "UPDATE job SET end_time=?, status=? WHERE id=?",
        (datetime.now().isoformat(), status, job_id)
    )
    conn.commit()
    conn.close()

def save_log(job_id, level, message):
    conn = db()
    conn.execute(
        "INSERT INTO log (job_id, timestamp, level, message) VALUES (?,?,?,?)",
        (job_id, datetime.now().isoformat(), level, message)
    )
    conn.commit()
    conn.close()

# ---------------- Logging ----------------
class DBQueueHandler(logging.Handler):
    def __init__(self, job_id):
        super().__init__()
        self.job_id = job_id

    def emit(self, record):
        msg = self.format(record)
        log_queue.put(msg)
        save_log(self.job_id, record.levelname, record.getMessage())

def configure_logging(job_id):
    logger = logging.getLogger()
    logger.handlers.clear()
    logger.setLevel(logging.INFO)

    handler = DBQueueHandler(job_id)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)s"
    ))
    logger.addHandler(handler)

# ---------------- Job ----------------

def cleanup_old_jobs(keep_last=50):
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        DELETE FROM log
        WHERE job_id NOT IN (
            SELECT id FROM job ORDER BY id DESC LIMIT ?
        )
    """, (keep_last,))

    cur.execute("""
        DELETE FROM job
        WHERE id NOT IN (
            SELECT id FROM job ORDER BY id DESC LIMIT ?
        )
    """, (keep_last,))

    conn.commit()
    conn.close()

def is_cancelled(job_id):
    conn = db()
    cur = conn.cursor()

    cur.execute(
        "SELECT cancel_requested FROM job WHERE id = ?",
        (job_id,)
    )

    row = cur.fetchone()
    conn.close()

    return row and row[0] == 1


def cleanup_jobs_older_than(days=7):
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        DELETE FROM log
        WHERE job_id IN (
            SELECT id FROM job
            WHERE start_time < datetime('now', ?)
        )
    """, (f"-{days} days",))

    cur.execute("""
        DELETE FROM job
        WHERE start_time < datetime('now', ?)
    """, (f"-{days} days",))

    conn.commit()
    conn.close()


def main_job(job_id):
    configure_logging(job_id)

    try:
        logging.info("Job started")
        for i in range(5):
            logging.info(f"Processing step {i}")
            time.sleep(1)
        logging.info("JOB_COMPLETED")
        finish_job(job_id, "SUCCESS")
    except Exception as e:
        logging.error(str(e))
        finish_job(job_id, "FAILED")

# ---------------- API ----------------

@app.route("/run")
def run():
    cleanup_old_jobs(keep_last=50)
    job_id = create_job()
    threading.Thread(target=main_job, args=(job_id,), daemon=True).start()
    return {"job_id": job_id}


@app.route("/logs")
def logs():
    def generate():
        while True:
            msg = log_queue.get()
            yield f"data: {msg}\n\n"
    return Response(
        stream_with_context(generate()),
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache"
        }
    )

@app.route("/jobs")
def jobs():
    conn = db()
    rows = conn.execute(
        "SELECT id, start_time, end_time, status FROM job ORDER BY id DESC"
    ).fetchall()
    conn.close()
    return jsonify([
        dict(id=r[0], start=r[1], end=r[2], status=r[3]) for r in rows
    ])

@app.route("/jobs/<int:job_id>/logs")
def job_logs(job_id):
    conn = db()
    rows = conn.execute(
        "SELECT timestamp, level, message FROM log WHERE job_id=? ORDER BY id",
        (job_id,)
    ).fetchall()
    conn.close()
    return jsonify([
        dict(time=r[0], level=r[1], message=r[2]) for r in rows
    ])


from flask import send_file
import tempfile

@app.route("/jobs/<int:job_id>/export")
def export_logs(job_id):
    conn = db()
    rows = conn.execute(
        "SELECT timestamp, level, message FROM log WHERE job_id=? ORDER BY id",
        (job_id,)
    ).fetchall()
    conn.close()

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".txt")
    with open(tmp.name, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(f"{r[0]} {r[1]} {r[2]}\n")

    return send_file(
        tmp.name,
        as_attachment=True,
        download_name=f"job_{job_id}_logs.txt"
    )

@app.post("/jobs/<int:job_id>/cancel")
def cancel_job(job_id):
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        UPDATE job
        SET cancel_requested = 1
        WHERE id = ? AND status = 'RUNNING'
    """, (job_id,))

    if cur.rowcount == 0:
        conn.close()
        return {"message": "Job not running"}, 400

    conn.commit()
    conn.close()

    return {"message": "Cancel requested"}

@app.delete("/jobs/<int:job_id>")
def delete_job(job_id):
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        DELETE FROM job
        WHERE id = ?
        AND status IN ('SUCCESS', 'FAILED', 'CANCELLED')
    """, (job_id,))

    if cur.rowcount == 0:
        conn.close()
        return {"message": "Job not deletable"}, 400

    conn.commit()
    conn.close()

    return {"message": "Job deleted"}

@app.get("/history")
def history():
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        SELECT id, status, created_at, updated_at
        FROM job
        ORDER BY id DESC
    """)

    rows = cur.fetchall()
    conn.close()

    return [
        {
            "id": r[0],
            "status": r[1],
            "created_at": r[2],
            "updated_at": r[3],
        }
        for r in rows
    ]


if __name__ == "__main__":
    init_db() 
    app.run(port=5000, debug=True)
