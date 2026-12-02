"""Retrieval-augmented generation pipeline for the chat runtime.

The package is intentionally composed of small, side-effect-free helpers so the
retrieval behaviour (query construction, pool selection, fusion, prompt
assembly, style extraction) can be unit-tested without PostgreSQL, Redis or a
model provider.
"""
