"""
app.py
REST API for the Automation Ticket System (frontend comes later).

    python -m backend.app                    # API on http://127.0.0.1:5000
    python -m backend.app --with-scheduler   # + fetch mail / process every N minutes
"""

from __future__ import annotations

import argparse
import logging

from flask import Flask, jsonify
from flask_cors import CORS

from backend import config
from backend.resources.common import jobs_bp, register_error_handlers
from backend.resources.email_resource import analyze_bp, emails_bp
from backend.resources.evaluation_resource import evaluation_bp, finetune_bp, system_bp
from backend.resources.form_resource import categories_bp, forms_bp
from backend.resources.ticket_resource import tickets_bp
from backend.seed import seed


def create_app() -> Flask:
    app = Flask(__name__)
    app.json.ensure_ascii = False           # keep Chinese readable in responses
    app.json.sort_keys = False
    CORS(app)                               # ReactJS frontend (later) on another port
    for bp in (forms_bp, categories_bp, tickets_bp, emails_bp, analyze_bp,
               evaluation_bp, finetune_bp, system_bp, jobs_bp):
        app.register_blueprint(bp)
    register_error_handlers(app)

    @app.get("/")
    def index():
        routes = sorted({f"{','.join(sorted(r.methods - {'HEAD', 'OPTIONS'}))} {r.rule}"
                         for r in app.url_map.iter_rules() if r.endpoint != "static"})
        return jsonify({"name": "Automation Ticket System API", "routes": routes})

    seed()                                   # first run: create default forms & categories
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-scheduler", action="store_true")
    ap.add_argument("--host", default=config.API_HOST)
    ap.add_argument("--port", type=int, default=config.API_PORT)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    application = create_app()
    if a.with_scheduler:
        from backend.scheduler import start_in_background
        start_in_background()
    application.run(host=a.host, port=a.port, debug=False, threaded=True)
