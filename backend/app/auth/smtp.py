"""SMTP email delivery for one-time codes.

The SMTP transport is injected (tests pass a fake; production uses stdlib
smtplib in a worker thread with a hard timeout). Credentials come from
settings as SecretStr and are used only to log in: they never appear in an
exception message, a log line or a delivered message. Failures raise
OtpDeliveryError with a fixed reason, never the server's reply text."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from collections.abc import Callable
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid
from typing import Protocol

from pydantic import SecretStr

from app.auth.email_templates import PRODUCT_NAME, render_sign_in_code
from app.auth.otp import OtpDeliveryError, generate_code


class SmtpTransport(Protocol):
    def send(self, message: EmailMessage) -> None:
        """Send or raise. May block: it runs in a worker thread."""


class StdlibSmtpTransport:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: SecretStr,
        starttls: bool,
        timeout: float,
        tls_context: ssl.SSLContext | None = None,
        implicit_tls: bool = False,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._starttls = starttls
        self._timeout = timeout
        self._tls_context = tls_context
        self._implicit_tls = implicit_tls

    def send(self, message: EmailMessage) -> None:
        if self._implicit_tls:
            # SMTPS (port 465): TLS from the first byte, so STARTTLS is not used.
            context = self._tls_context or ssl.create_default_context()
            with smtplib.SMTP_SSL(
                self._host, self._port, timeout=self._timeout, context=context
            ) as secure:
                secure.login(self._username, self._password.get_secret_value())
                secure.send_message(message)
            return
        with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as client:
            if self._starttls:
                client.starttls(context=self._tls_context or ssl.create_default_context())
            client.login(self._username, self._password.get_secret_value())
            client.send_message(message)


class SmtpOtpProvider:
    def __init__(
        self,
        transport: SmtpTransport,
        *,
        sender: str,
        timeout: float,
        public_origin: str = "https://finshot.ksaklabs.com",
        ttl_seconds: int = 300,
        run_in_thread: Callable[..., object] = asyncio.to_thread,
    ) -> None:
        self._transport = transport
        self._sender = with_display_name(sender, PRODUCT_NAME)
        self._sender_domain = _domain_of(sender)
        self._timeout = timeout
        self._origin = public_origin
        self._ttl = ttl_seconds
        self._run = run_in_thread

    def new_code(self) -> str:
        return generate_code()

    async def deliver(self, destination: str, code: str) -> None:
        rendered = render_sign_in_code(
            code=code, recipient=destination, ttl_seconds=self._ttl, public_origin=self._origin
        )
        message = EmailMessage()
        message["From"] = self._sender
        message["To"] = destination
        message["Subject"] = rendered.subject
        # Date and Message-ID help spam filters; the SMTP library adds neither.
        message["Date"] = formatdate(localtime=False)
        message["Message-ID"] = make_msgid(domain=self._sender_domain or None)
        message["Auto-Submitted"] = "auto-generated"
        message.set_content(rendered.text)
        message.add_alternative(rendered.html, subtype="html")
        try:
            # The thread cannot be cancelled, so the wait is bounded here as
            # well as by the socket timeout inside the transport.
            await asyncio.wait_for(
                self._run(self._transport.send, message),  # type: ignore[arg-type]
                timeout=self._timeout + 5,
            )
        except TimeoutError as exc:
            raise OtpDeliveryError("smtp timed out") from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise OtpDeliveryError(f"smtp failed ({type(exc).__name__})") from exc


def with_display_name(sender: str, name: str) -> str:
    """'a@x.com' -> 'FinShot <a@x.com>'; a sender that already names itself is
    kept, so SMTP_FROM='FinShot <a@x.com>' and a bare address both work."""
    parsed = getaddresses([sender])
    if len(parsed) != 1 or not parsed[0][1]:
        return sender
    display, address = parsed[0]
    if display:
        return sender
    # addr_spec keeps a quoted local part ("ops team"@x.com) exactly as written.
    return str(Address(display_name=name, addr_spec=address))


def _domain_of(sender: str) -> str:
    parsed = getaddresses([sender])
    return parsed[0][1].rpartition("@")[2] if parsed and parsed[0][1] else ""
