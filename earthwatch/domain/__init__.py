"""Pure domain layer: models, rules, policy and the analysis pipeline.

This layer must stay free of FastAPI, SQL, HTTP and filesystem access so its
rules remain testable in isolation. Some modules here are provenance-pinned by
path; see docs/ARCHITECTURE.md.
"""
