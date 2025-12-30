from flask import Flask, Response, stream_with_context
from flask_cors import CORS
import logging, threading, queue, time

app = Flask(__name__)

CORS(app, resources={r"/*": {"origins": "*"}})

log_queue = queue.Queue()

class QueueLogHandler(logging.Handler):
    def emit(self, record):
        log_queue.put(self.format(record))

def configure_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[QueueLogHandler()]
    )

def main_job():
    logging.info("Job started")
    for i in range(5):
        logging.info(f"Step {i}")
        time.sleep(1)
    logging.info("JOB_COMPLETED")

@app.route("/run")
def run():
    threading.Thread(target=main_job, daemon=True).start()
    return {"status": "started"}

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
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"
        }
    )

if __name__ == "__main__":
    configure_logging()
    app.run(port=5000, debug=True)
