"""Digest schedule, templates, tokens and the SMTP provider's outcome classification. SYNTHETIC data only."""

from __future__ import annotations

import socket
import threading
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.notifications import templates
from app.notifications.config import DigestSettings
from app.notifications.providers import (
    AmbiguousDelivery, ConsoleEmailProvider, DeliveryError, OutgoingEmail, SmtpEmailProvider, build_mime,
)
from app.notifications.schedule import next_occurrence, validate_timezone
from app.notifications.tokens import SCOPE, make_unsubscribe_token, read_unsubscribe_token
from tests.digest_helpers import settings

FRIDAY = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)  # a Friday


# ------------------------------------------------------------------------------------------- schedule
def test_default_is_monday_9am_kolkata():
    n = next_occurrence("weekly", "Asia/Kolkata", 9, 0, FRIDAY)
    assert n == datetime(2026, 12, 21, 3, 30, tzinfo=UTC)  # Mon 09:00 IST = 03:30 UTC
    assert n.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%a %H:%M") == "Mon 09:00"


def test_weekly_strictly_after_and_same_day_rollover():
    mon = datetime(2026, 12, 21, 3, 30, tzinfo=UTC)
    assert next_occurrence("weekly", "Asia/Kolkata", 9, 0, mon) == mon + timedelta(days=7)  # not "now"
    assert next_occurrence("weekly", "Asia/Kolkata", 9, 0, mon - timedelta(seconds=1)) == mon


def test_daily_uses_local_wall_clock_across_dst():
    ny = "America/New_York"
    est = next_occurrence("daily", ny, 9, 0, datetime(2026, 3, 6, 15, 0, tzinfo=UTC))   # 7 Mar 09:00 EST = 14:00 UTC
    edt = next_occurrence("daily", ny, 9, 0, datetime(2026, 3, 7, 15, 0, tzinfo=UTC))   # DST began 8 Mar 02:00
    assert est == datetime(2026, 3, 7, 14, 0, tzinfo=UTC) and edt == datetime(2026, 3, 8, 13, 0, tzinfo=UTC)
    assert est.astimezone(ZoneInfo(ny)).hour == edt.astimezone(ZoneInfo(ny)).hour == 9


def test_disabled_has_no_schedule_and_timezone_validation():
    assert next_occurrence("disabled", "Asia/Kolkata", 9, 0, FRIDAY) is None
    assert validate_timezone("Europe/Berlin") == "Europe/Berlin"
    for bad in ("", "Mars/Olympus", "../etc/passwd", "UTC+5", "x" * 80):
        with pytest.raises(ValueError):
            validate_timezone(bad)


# --------------------------------------------------------------------------------------------- tokens
def test_unsubscribe_token_roundtrip_scope_and_tamper():
    secret, uid = "s" * 40, uuid.uuid4()
    tok = make_unsubscribe_token(secret, uid)
    assert read_unsubscribe_token(secret, tok) == uid
    assert read_unsubscribe_token("t" * 40, tok) is None and read_unsubscribe_token(secret, tok[:-3] + "abc") is None
    assert read_unsubscribe_token(secret, "garbage") is None
    import jwt  # an ordinary access-style token (other audience/scope) must not work, and vice versa
    other = jwt.encode({"sub": str(uid), "aud": "sponsorship-intel-web", "iss": "sponsorship-intel", "iat": 1}, secret, "HS256")
    assert read_unsubscribe_token(secret, other) is None
    assert SCOPE == "digest_email_unsubscribe"


# ------------------------------------------------------------------------------------------ templates
def _items(brand="Glowleaf <b>&Co", title='Creators "wanted" <script>alert(1)</script>', lead_id=None):
    return [{"snapshot": {"brand_name": brand, "event_title": title, "reason": "Fits <i>your</i> niche", "score": 81.4,
                          "sponsorship_confirmed": False}, "lead_id": str(lead_id or uuid.uuid4())}]


def test_templates_escape_html_and_include_required_fields():
    did, lid = uuid.uuid4(), uuid.uuid4()
    subj, text, html = templates.render("http://localhost:3000", did, _items(lead_id=lid), "http://localhost:3000/unsubscribe?token=T")
    assert "<script>" not in html and "&lt;script&gt;" in html and "&lt;b&gt;" in html and "&amp;Co" in html
    assert "<i>" not in html
    for part in (text, html):
        assert "Glowleaf" in part and "Fits" in part and f"/dashboard/opportunities/{lid}" in part
        assert "Not confirmed" in part and "unsubscribe" in part.lower()
    assert "Not confirmed" in text and subj.startswith("Your sponsorship digest: 1 new opportunity")
    confirmed = _items()
    confirmed[0]["snapshot"]["sponsorship_confirmed"] = True
    assert "confirmed by a reviewer" in templates.render("http://x.test", did, confirmed, "u")[1]
    gone = _items(); gone[0]["lead_id"] = None
    assert "no longer available" in templates.render("http://x.test", did, gone, "u")[1]


def test_mime_headers_reject_injection_and_carry_unsubscribe():
    s = settings()
    msg = OutgoingEmail("a@example.com", "Hi", "t", "<p>h</p>", "<m1@x.local>", "http://localhost:3000/api/notifications/unsubscribe?token=T")
    mime = build_mime(s, msg)
    assert mime["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and "unsubscribe?token=T" in mime["List-Unsubscribe"]
    with pytest.raises(Exception):
        build_mime(s, OutgoingEmail("a@example.com", "Hi\r\nBcc: evil@example.com", "t", "h", "<m@x>", "u"))


def test_long_unsubscribe_header_is_not_rfc2047_encoded():
    url = "http://localhost:3000/api/notifications/unsubscribe?token=" + "A" * 400
    raw = build_mime(settings(), OutgoingEmail("a@example.com", "Hi", "t", "<p>h</p>", "<m1@x.local>", url)).as_bytes()
    assert f"List-Unsubscribe: <{url}>".encode() in raw and b"=?utf-8?" not in raw.split(b"\r\n\r\n")[0]


def test_settings_validation():
    with pytest.raises(ValueError):
        settings(email_provider="smtp")  # no host
    with pytest.raises(ValueError):
        settings(app_base_url="javascript:alert(1)")
    with pytest.raises(ValueError):
        settings(smtp_starttls=True, smtp_use_ssl=True)
    assert settings().email_provider == "console" and settings().digest_min_score == 60 and settings().digest_max_leads == 5


def test_console_provider_simulates():
    r = ConsoleEmailProvider().send(OutgoingEmail("a@example.com", "s", "t", "h", "<m@x>", "u"))
    assert r.simulated is True


# ----------------------------------------------------------------------- SMTP outcome classification
class FakeSmtpServer(threading.Thread):
    """Minimal local SMTP server. mode: ok | rcpt550 | rcpt450 | data554 | drop_in_data | refuse_mail"""

    def __init__(self, mode: str) -> None:
        super().__init__(daemon=True)
        self.mode, self.received = mode, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.start()

    def run(self) -> None:
        conn, _ = self.sock.accept()
        f = conn.makefile("rwb", buffering=0)
        w = lambda s: f.write((s + "\r\n").encode())  # noqa: E731
        w("220 fake ready")
        try:
            while True:
                line = f.readline().decode().strip()
                if not line:
                    break
                cmd = line.split()[0].upper()
                if cmd in ("EHLO", "HELO"):
                    w("250 fake")
                elif cmd == "MAIL":
                    w("250 ok")
                elif cmd == "RCPT":
                    w({"rcpt550": "550 no such user", "rcpt450": "450 try later"}.get(self.mode, "250 ok"))
                elif cmd == "DATA":
                    w("354 go")
                    body = b""
                    while not body.endswith(b"\r\n.\r\n"):
                        chunk = f.readline()
                        if not chunk:
                            break
                        body += chunk
                        if self.mode == "drop_in_data" and len(body) > 200:
                            conn.close()  # connection lost after the body started: outcome unknown
                            return
                    self.received.append(body)
                    w("554 rejected" if self.mode == "data554" else "250 queued")
                elif cmd == "QUIT":
                    w("221 bye")
                    break
        finally:
            conn.close()
            self.sock.close()


def _smtp(mode: str):
    srv = FakeSmtpServer(mode)
    return srv, SmtpEmailProvider(settings(email_provider="smtp", smtp_host="127.0.0.1", smtp_port=srv.port,
                                            smtp_timeout_seconds=3))


MSG = OutgoingEmail("dana@example.com", "Subject", "text " * 100, "<p>" + "html " * 100 + "</p>", "<m@x.local>", "http://x/u")


def test_smtp_accepted():
    srv, p = _smtp("ok")
    assert p.send(MSG).simulated is False
    srv.join(3)
    assert srv.received and b"List-Unsubscribe" in srv.received[0]


@pytest.mark.parametrize("mode,code,retryable", [("rcpt550", "smtp_recipient_550", False),
                                                 ("rcpt450", "smtp_recipient_450", True),
                                                 ("data554", "smtp_data_554", False)])
def test_smtp_definite_failures(mode, code, retryable):
    _, p = _smtp(mode)
    with pytest.raises(DeliveryError) as e:
        p.send(MSG)
    assert (e.value.code, e.value.retryable) == (code, retryable)


def test_smtp_connection_refused_is_retryable_definite_failure():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    p = SmtpEmailProvider(settings(email_provider="smtp", smtp_host="127.0.0.1", smtp_port=port, smtp_timeout_seconds=2))
    with pytest.raises(DeliveryError) as e:
        p.send(MSG)
    assert e.value.retryable and e.value.code == "smtp_connect"


def test_smtp_connection_lost_during_data_is_ambiguous():
    _, p = _smtp("drop_in_data")
    with pytest.raises(AmbiguousDelivery):
        p.send(MSG)
