"""Persistence. SQLAlchemy 2 async + asyncpg; schema managed by Alembic.

Reference schema: migrations/0001_init.sql (P1-T5 turns it into an Alembic revision).
Hot state (health, scores, session pins, decision cache) lives in Redis; see
docs/DATA_MODEL.md for the key layout.
"""
