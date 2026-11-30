"""Conversation state in Redis (Unaiza). DATA ACCESS layer.

Keys: wa:conv:{phone} (ConversationState, 24 h) and wa:seen:{wamid} (dedupe, 48 h).
Reads and writes only: no business rules, no Postgres, no FastAPI.
"""
