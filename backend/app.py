"""
The Flask app: registers every route module and turns errors into JSON.

Start it with  python -m backend serve  (see backend/__main__.py).

Errors are always JSON {"error": <code>, "message": <text>}:
  400 validation_error / bad_request   a broken rule or a bad value
  404 not_found                        unknown id or URL
  422 invalid_input                    the body does not match the schema ("details" lists the fields)
  502 graph_error                      Microsoft Graph refused or failed
  503 llm_unavailable                  Ollama is not running or too slow
"""

from __future__ import annotations

import logging

import pydantic
from flask import Flask, jsonify
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from backend.ai.llm import LLMError
from backend.api import emails, forms, system, tickets
from backend.db import NotFoundError
from backend.schemas import BadRequestError
from backend.seed import seed
from backend.services.graph import GraphError

log = logging.getLogger("api")


def create_app() -> Flask:
    app = Flask(__name__)
    app.json.ensure_ascii = False           # keep Chinese readable in responses
    app.json.sort_keys = False
    CORS(app)                               # the React frontend will run on another port
    for module in (forms, emails, tickets, system):
        app.register_blueprint(module.bp)

    @app.get("/")
    def index():
        """Every route, so you can see the whole API in a browser."""
        routes = sorted({f"{','.join(sorted(r.methods - {'HEAD', 'OPTIONS'}))} {r.rule}"
                         for r in app.url_map.iter_rules() if r.endpoint != "static"})
        return jsonify({"name": "Automation Ticket System API", "routes": routes})

    @app.errorhandler(NotFoundError)
    def not_found(e):
        return jsonify(error="not_found", message=f"'{e.args[0]}' was not found"), 404

    @app.errorhandler(BadRequestError)
    def bad_rule(e):
        return jsonify(error="validation_error", message=str(e)), 400

    @app.errorhandler(pydantic.ValidationError)
    def invalid_input(e):
        details = [{"field": ".".join(map(str, err["loc"])), "message": err["msg"]} for err in e.errors()]
        return jsonify(error="invalid_input", details=details), 422

    @app.errorhandler(ValueError)
    def bad_value(e):
        return jsonify(error="bad_request", message=str(e)), 400

    @app.errorhandler(GraphError)
    def graph_error(e):
        return jsonify(error="graph_error", message=str(e)), 502

    @app.errorhandler(LLMError)
    def llm_unavailable(e):
        return jsonify(error="llm_unavailable", message=str(e)), 503

    @app.errorhandler(HTTPException)
    def http_error(e):
        message = "route not found" if e.code == 404 else e.description
        return jsonify(error=e.name.lower().replace(" ", "_"), message=message), e.code

    @app.errorhandler(Exception)
    def unexpected(e):
        log.exception("unexpected error")
        return jsonify(error="internal_error", message=f"{type(e).__name__}: {e}"), 500

    seed()                                   # first run: create the default forms and categories
    return app
