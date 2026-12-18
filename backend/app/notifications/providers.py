"""Replaceable email provider interface. `console` simulates (nothing leaves the system and the delivery is NOT
counted as a notification); `smtp` talks to a configured server (Mailpit in development).

Outcome model (no exactly-once claim):
  returns SendResult   the server accepted the message (SMTP 250 after DATA) or it was simulated
  DeliveryError        definitely NOT accepted (connect/auth/recipient/4xx/5xx reply before or at end of DATA);
                       `retryable` says whether a retry may help
  AmbiguousDelivery    the connection failed/timed out while the message body was in flight: it may or may not
                       have been delivered. Never retried automatically (a retry could duplicate it).
"""

from __future__ import annotations

import logging
import smtplib
import socket
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from typing import Protocol

from app.notifications.config import DigestSettings

logger = logging.getLogger("app.notifications.providers")


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str
    message_id: str
    unsubscribe_url: str  # one-click POST endpoint (RFC 8058)


@dataclass(frozen=True)
class SendResult:
    provider: str
    simulated: bool


class DeliveryError(Exception):
    def __init__(self, code: str, retryable: bool) -> None:
        super().__init__(code)
        self.code, self.retryable = code, retryable


class AmbiguousDelivery(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EmailProvider(Protocol):
    name: str

    def send(self, message: OutgoingEmail) -> SendResult: ...


def build_mime(settings: DigestSettings, m: OutgoingEmail) -> EmailMessage:
    # Fold only at the RFC 5322 hard limit (998): a long URL token must stay a plain, unencoded value (RFC 2047 words are invalid in
    # List-Unsubscribe). Header values containing line breaks are still rejected by the policy.
    msg = EmailMessage(policy=policy.SMTP.clone(max_line_length=998))
    msg["From"] = formataddr((settings.email_from_name, settings.email_from_address))
    msg["To"] = m.to
    msg["Subject"] = m.subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = m.message_id
    msg["List-Unsubscribe"] = f"<{m.unsubscribe_url}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(m.text)
    msg.add_alternative(m.html, subtype="html")
    return msg


class ConsoleEmailProvider:
    name = "console"

    def send(self, message: OutgoingEmail) -> SendResult:
        # Metadata only: no recipient address, no body.
        domain = message.to.rsplit("@", 1)[-1]
        logger.info("email.simulated message_id=%s to_domain=%s chars=%d", message.message_id, domain, len(message.text))
        return SendResult("console", simulated=True)


class SmtpEmailProvider:
    name = "smtp"

    def __init__(self, settings: DigestSettings) -> None:
        self.s = settings

    def send(self, message: OutgoingEmail) -> SendResult:
        s = self.s
        mime = build_mime(s, message)
        smtp: smtplib.SMTP | None = None
        try:
            try:
                cls = smtplib.SMTP_SSL if s.smtp_use_ssl else smtplib.SMTP
                smtp = cls(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
                smtp.ehlo()
                if s.smtp_starttls:
                    smtp.starttls()
                    smtp.ehlo()
                if s.smtp_username:
                    smtp.login(s.smtp_username, s.smtp_password.get_secret_value() if s.smtp_password else "")
                code, _ = smtp.mail(s.email_from_address)
                if code != 250:
                    raise DeliveryError(f"smtp_sender_{code}", code // 100 == 4)
                code, _ = smtp.rcpt(message.to)
                if code not in (250, 251):
                    raise DeliveryError(f"smtp_recipient_{code}", code // 100 == 4)
            except DeliveryError:
                raise
            except smtplib.SMTPAuthenticationError:
                raise DeliveryError("smtp_auth", False) from None
            except smtplib.SMTPResponseException as exc:
                raise DeliveryError(f"smtp_{exc.smtp_code}", exc.smtp_code // 100 == 4) from None
            except (smtplib.SMTPException, OSError):
                raise DeliveryError("smtp_connect", True) from None
            # --- the message body is about to be transmitted: failures from here on may be ambiguous ---
            try:
                code, _ = smtp.data(mime.as_bytes())  # data() returns the final reply; it does not raise on 4xx/5xx
                if code != 250:
                    raise DeliveryError(f"smtp_data_{code}", code // 100 == 4)
            except DeliveryError:
                raise
            except smtplib.SMTPDataError as exc:  # the server answered with a definite reply code
                raise DeliveryError(f"smtp_data_{exc.smtp_code}", exc.smtp_code // 100 == 4) from None
            except (smtplib.SMTPServerDisconnected, socket.timeout, TimeoutError, OSError):
                raise AmbiguousDelivery("smtp_data_interrupted") from None
            return SendResult("smtp", simulated=False)
        finally:
            if smtp is not None:
                try:
                    smtp.quit()
                except Exception:  # noqa: BLE001 - closing must never mask the outcome
                    try:
                        smtp.close()
                    except Exception:  # noqa: BLE001
                        pass


def build_provider(settings: DigestSettings) -> EmailProvider:
    return SmtpEmailProvider(settings) if settings.email_provider == "smtp" else ConsoleEmailProvider()
