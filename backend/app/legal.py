"""Terms / privacy notice versioning.

DEVELOPMENT PLACEHOLDER: the documents served at /legal/terms and /legal/privacy are not
legal agreements. Replace them (and bump CURRENT_TERMS_VERSION) before any production use.
Accepting the terms is NOT consent to connect social accounts, send outreach or process
unrelated personal data; those permissions are collected separately in future phases.
"""

from typing import Final

CURRENT_TERMS_VERSION: Final[str] = "dev-placeholder-2026-12-17"
TERMS_ARE_PLACEHOLDER: Final[bool] = True
TERMS_PATH: Final[str] = "/legal/terms"
PRIVACY_PATH: Final[str] = "/legal/privacy"
