"""The branded FinShot sign-in code email and the SMTPS (port 465) transport."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from app.auth.email_templates import describe_ttl, render_sign_in_code
from app.auth.providers import build_email_provider
from app.auth.smtp import SmtpOtpProvider, StdlibSmtpTransport, with_display_name
from tests.conftest import SettingsFactory

ORIGIN = "https://finshot.ksaklabs.com"


class Recording:
    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []

    def send(self, message: EmailMessage) -> None:
        self.messages.append(message)


def _send(provider: SmtpOtpProvider, to: str = "alice@example.com") -> EmailMessage:
    transport: Any = provider._transport
    asyncio.run(provider.deliver(to, "506390"))
    message: EmailMessage = transport.messages[-1]
    return message


def test_render_is_finshot_branded_with_code_expiry_and_security_line() -> None:
    email = render_sign_in_code(
        code="506390", recipient="alice@example.com", ttl_seconds=300, public_origin=ORIGIN
    )
    assert email.subject == "Your FinShot sign-in code"
    for body in (email.text, email.html):
        assert "506390" in body
        assert "5 minutes" in body
        assert "FinShot" in body
        assert "Tradeo" not in body
        assert "ignore this email" in body
        assert "alice@example.com" in body
    assert f'src="{ORIGIN}/brand/finshot-gold-fin.png"' in email.html
    assert "prefers-color-scheme: dark" in email.html
    assert 'role="presentation"' in email.html


def test_code_stays_out_of_the_subject_and_preview_text() -> None:
    email = render_sign_in_code(
        code="506390", recipient="a@example.com", ttl_seconds=300, public_origin=ORIGIN
    )
    preheader = email.html.split('mso-hide:all;">', 1)[1].split("</div>", 1)[0]
    assert "506390" not in email.subject and "506390" not in preheader


def test_dynamic_values_are_html_escaped() -> None:
    email = render_sign_in_code(
        code="<b>1</b>",
        recipient='"><script>x</script>@example.com',
        ttl_seconds=300,
        public_origin=ORIGIN,
    )
    assert "<script>" not in email.html and "<b>1</b>" not in email.html
    assert "&lt;script&gt;" in email.html


@pytest.mark.parametrize(
    ("seconds", "text"), [(300, "5 minutes"), (60, "1 minute"), (90, "90 seconds")]
)
def test_ttl_wording(seconds: int, text: str) -> None:
    assert describe_ttl(seconds) == text


def test_message_is_multipart_with_deliverability_headers() -> None:
    provider = SmtpOtpProvider(
        Recording(), sender="finshot@ksaklabs.com", timeout=1, public_origin=ORIGIN, ttl_seconds=120
    )
    message = _send(provider)
    assert message.get_content_type() == "multipart/alternative"
    plain, html = message.get_body(("plain",)), message.get_body(("html",))
    assert plain is not None and html is not None
    assert "506390" in plain.get_content() and "2 minutes" in plain.get_content()
    assert "506390" in html.get_content()
    assert message["From"] == "FinShot <finshot@ksaklabs.com>"
    assert message["Subject"] == "Your FinShot sign-in code"
    assert message["Message-ID"].endswith("@ksaklabs.com>")
    assert message["Date"]
    assert message["Auto-Submitted"] == "auto-generated"


@pytest.mark.parametrize(
    ("sender", "expected"),
    [
        ("finshot@ksaklabs.com", "FinShot <finshot@ksaklabs.com>"),
        ("FinShot <finshot@ksaklabs.com>", "FinShot <finshot@ksaklabs.com>"),
        ("Ops <ops@example.com>", "Ops <ops@example.com>"),
        ('"ops team"@example.com', 'FinShot <"ops team"@example.com>'),
    ],
)
def test_sender_gets_finshot_display_name_only_when_missing(sender: str, expected: str) -> None:
    assert with_display_name(sender, "FinShot") == expected


def test_provider_uses_settings_origin_and_ttl(make_settings: SettingsFactory) -> None:
    settings = make_settings(
        otp_email_provider="smtp",
        smtp_host="smtp.hostinger.com",
        smtp_port=465,
        smtp_ssl=True,
        smtp_starttls=False,
        smtp_from="finshot@ksaklabs.com",
        smtp_username="finshot@ksaklabs.com",
        smtp_password="p",
        otp_ttl_seconds=180,
    )
    transport = Recording()
    provider = build_email_provider(settings, transport)
    assert isinstance(provider, SmtpOtpProvider)
    message = _send(provider)
    html = message.get_body(("html",))
    assert html is not None
    content = html.get_content()
    assert f"{settings.public_origin}/brand/finshot-gold-fin.png" in content
    assert "3 minutes" in content


@pytest.mark.parametrize("env", ["staging", "production"])
def test_smtps_is_accepted_when_deployed_but_no_tls_is_not(
    make_settings: SettingsFactory, env: str
) -> None:
    base: dict[str, Any] = {
        "app_env": env,
        "otp_email_provider": "smtp",
        "smtp_host": "smtp.hostinger.com",
        "smtp_from": "finshot@ksaklabs.com",
        "smtp_username": "finshot@ksaklabs.com",
        "smtp_password": "p",
        "smtp_starttls": False,
    }
    assert make_settings(smtp_ssl=True, **base).smtp_ssl
    with pytest.raises(ValidationError, match="SMTP_STARTTLS or SMTP_SSL"):
        make_settings(smtp_ssl=False, **base)
    alerts = {**base, "otp_email_provider": "disabled", "notify_email_provider": "smtp"}
    assert make_settings(smtp_ssl=True, **alerts).notify_email_provider == "smtp"
    with pytest.raises(ValueError, match="SMTP_SSL"):
        make_settings(smtp_ssl=False, **alerts)


def test_implicit_tls_transport_uses_smtp_ssl_and_never_starttls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, Any] = {}

    class FakeSSL:
        def __init__(self, host: str, port: int, *, timeout: float, context: Any) -> None:
            calls.update(host=host, port=port, timeout=timeout, context=context)

        def __enter__(self) -> FakeSSL:
            return self

        def __exit__(self, *exc: object) -> None:
            calls["closed"] = True

        def starttls(self, **_: Any) -> None:  # pragma: no cover - must not run
            raise AssertionError("STARTTLS must not be used with SMTPS")

        def login(self, user: str, password: str) -> None:
            calls["login"] = (user, password)

        def send_message(self, message: EmailMessage) -> None:
            calls["sent"] = message["Subject"]

    def no_plain_smtp(*_: Any, **__: Any) -> None:
        raise AssertionError("plain SMTP must not be used with SMTPS")

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setattr(smtplib, "SMTP", no_plain_smtp)
    transport = StdlibSmtpTransport(
        host="smtp.hostinger.com",
        port=465,
        username="finshot@ksaklabs.com",
        password=SecretStr("pw"),
        starttls=True,
        timeout=7,
        implicit_tls=True,
    )
    message = EmailMessage()
    message["Subject"] = "hi"
    transport.send(message)
    assert calls["host"] == "smtp.hostinger.com" and calls["port"] == 465
    assert calls["timeout"] == 7 and isinstance(calls["context"], ssl.SSLContext)
    assert calls["context"].verify_mode == ssl.CERT_REQUIRED
    assert calls["login"] == ("finshot@ksaklabs.com", "pw")
    assert calls["sent"] == "hi" and calls["closed"]


# ---------------------------------------------------------------- email-test


def _smtp_settings(make_settings: SettingsFactory) -> Any:
    return make_settings(
        otp_email_provider="smtp",
        smtp_host="smtp.hostinger.com",
        smtp_port=465,
        smtp_ssl=True,
        smtp_starttls=False,
        smtp_from="finshot@ksaklabs.com",
        smtp_username="finshot@ksaklabs.com",
        smtp_password="test-smtp-canary-password",
    )


def test_email_test_sends_a_sample_code_and_prints_no_secrets(
    make_settings: SettingsFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from app.auth import admin

    transport = Recording()
    import app.auth.providers as providers

    original = providers.build_email_provider
    monkeypatch.setattr(
        providers, "build_email_provider", lambda settings: original(settings, transport)
    )
    code = asyncio.run(admin._email_test(_smtp_settings(make_settings), "me@example.com"))
    out = capsys.readouterr()
    assert code == 0 and "m***@example.com" in out.out
    assert "test-smtp-canary-password" not in out.out + out.err
    assert len(transport.messages) == 1 and transport.messages[0]["To"] == "me@example.com"


def test_email_test_refuses_without_smtp_and_bad_addresses(
    make_settings: SettingsFactory,
) -> None:
    from app.auth import admin

    assert asyncio.run(admin._email_test(make_settings(), "me@example.com")) == 1
    assert asyncio.run(admin._email_test(_smtp_settings(make_settings), "not-an-email")) == 2
