"""Postgres reads and writes for the WhatsApp agent (Unaiza). DATA ACCESS layer.

Queries only: no business rules, no FastAPI, no Redis.
"""
# Phone -> retailer is shared with the web login, so it stays in app/identity.py
# and is re-exported here rather than copied.
from app.identity import retailer_for_phone  # noqa: F401
