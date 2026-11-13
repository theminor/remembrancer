"""Remembrancer: standalone legal meeting-memo pipeline.

Four passes with deterministic guardrails: transcript (or audio) in,
quote-verified memo DOCX + email + note out. This package starts with
the config + provider-selection layer; pipeline passes land in
subsequent commits.
"""

__version__ = "0.0.1"
