# ruff: noqa: E501  (the HTML email template keeps one element per line)
"""Branded FinShot sign-in code email: subject, plain text and HTML.

The HTML is table-based with inline styles so it renders in Gmail, Outlook and
Apple Mail. It has a light design by default and a dark variant for clients
that honour `prefers-color-scheme` (Apple Mail, Outlook for Mac, some mobile
apps). The logo is a remote image on the public site; when a client blocks
images, the FinShot wordmark next to it is plain text, so the header still
reads correctly. Every dynamic value is HTML-escaped."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

PRODUCT_NAME = "FinShot"
LOGO_PATH = "/brand/finshot-gold-fin.png"

# Brand colours, taken from frontend/src/app/globals.css and the logo file.
_INK = "#151619"
_GOLD = "#f5c638"
_GOLD_TEXT = "#825b03"
_MUTED = "#5d5e65"
_BORDER = "#dededc"
_CANVAS = "#f4f4f2"
_CODE_BG = "#f4f4f2"

_FONT = (
    "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, "
    "'Helvetica Neue', Helvetica, Arial, sans-serif"
)
_MONO = "'SF Mono', SFMono-Regular, Menlo, Consolas, 'Liberation Mono', 'Courier New', monospace"


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    text: str
    html: str


def describe_ttl(seconds: int) -> str:
    """300 -> '5 minutes', 60 -> '1 minute', 90 -> '90 seconds'."""
    if seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"
    return f"{seconds} seconds"


def render_sign_in_code(
    *,
    code: str,
    recipient: str,
    ttl_seconds: int,
    public_origin: str,
) -> RenderedEmail:
    expiry = describe_ttl(ttl_seconds)
    site = public_origin.split("://", 1)[-1]
    subject = f"Your {PRODUCT_NAME} sign-in code"
    text = (
        f"{PRODUCT_NAME}\n"
        "\n"
        "Enter this code to sign in\n"
        "\n"
        f"    {code}\n"
        "\n"
        f"Enter this code on {PRODUCT_NAME} to finish signing in. "
        f"It expires in {expiry} and works only once.\n"
        "\n"
        "Didn't request this code? You can safely ignore this email. Someone may "
        "have typed your email address by mistake. Never share this code: "
        f"{PRODUCT_NAME} will never ask you for it by phone, chat or email.\n"
        "\n"
        "--\n"
        f"This email was sent to {recipient} because a sign-in code was requested "
        f"for your {PRODUCT_NAME} account.\n"
        f"{PRODUCT_NAME} · {site}\n"
    )
    html = _HTML.format(
        product=PRODUCT_NAME,
        subject=escape(subject),
        preheader=escape(f"Use this code to sign in. It expires in {expiry}."),
        logo_url=escape(public_origin + LOGO_PATH, quote=True),
        origin=escape(public_origin, quote=True),
        site=escape(site),
        code=escape(code),
        expiry=escape(expiry),
        recipient=escape(recipient),
        font=_FONT,
        mono=_MONO,
        ink=_INK,
        gold=_GOLD,
        gold_text=_GOLD_TEXT,
        muted=_MUTED,
        border=_BORDER,
        canvas=_CANVAS,
        code_bg=_CODE_BG,
    )
    return RenderedEmail(subject=subject, text=text, html=html)


# Doubled braces are literal CSS braces for str.format.
_HTML = """<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<title>{subject}</title>
<style>
  body, table, td {{ font-family: {font}; }}
  a {{ color: {gold_text}; }}
  @media (max-width: 600px) {{
    .card {{ width: 100% !important; }}
    .pad {{ padding-left: 24px !important; padding-right: 24px !important; }}
    .code {{ font-size: 32px !important; letter-spacing: 8px !important; }}
    .title {{ font-size: 24px !important; line-height: 30px !important; }}
  }}
  @media (prefers-color-scheme: dark) {{
    .canvas {{ background-color: #101012 !important; }}
    .card {{ background-color: #18181b !important; border-color: #2b2b30 !important; }}
    .ink {{ color: #f5f4f2 !important; }}
    .muted {{ color: #a4a3ad !important; }}
    .codebox {{ background-color: #222225 !important; border-color: #2b2b30 !important; border-left-color: #ffd348 !important; }}
    .code {{ color: #ffd348 !important; }}
    .rule {{ border-color: #2b2b30 !important; }}
    a {{ color: #ffda66 !important; }}
  }}
</style>
</head>
<body class="canvas" style="margin:0;padding:0;background-color:{canvas};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;mso-hide:all;">{preheader}</div>
<table role="presentation" class="canvas" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:{canvas};">
  <tr>
    <td align="center" style="padding:32px 12px;">
      <table role="presentation" class="card" width="560" cellpadding="0" cellspacing="0" border="0" style="width:560px;max-width:560px;background-color:#ffffff;border:1px solid {border};border-radius:12px;">
        <tr>
          <td class="pad" style="padding:32px 40px 8px 40px;">
            <table role="presentation" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td width="40" height="40" style="width:40px;height:40px;background-color:{ink};border-radius:8px;" align="center" valign="middle">
                  <img src="{logo_url}" width="32" height="32" alt="" style="display:block;width:32px;height:32px;border:0;">
                </td>
                <td class="ink" style="padding-left:10px;font-family:{font};font-size:24px;line-height:28px;font-weight:700;letter-spacing:-1px;color:{ink};">{product}</td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td class="pad ink title" style="padding:24px 40px 0 40px;font-family:{font};font-size:28px;line-height:34px;font-weight:700;color:{ink};">
            Enter this code to sign in
          </td>
        </tr>
        <tr>
          <td class="pad ink" style="padding:12px 40px 0 40px;font-family:{font};font-size:16px;line-height:24px;color:{ink};">
            Enter this code on {product} to finish signing in. It expires in <strong>{expiry}</strong> and works only once.
          </td>
        </tr>
        <tr>
          <td class="pad" style="padding:24px 40px 0 40px;">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td class="codebox" align="center" style="background-color:{code_bg};border:1px solid {border};border-left:4px solid {gold};border-radius:8px;padding:20px 12px;">
                  <span class="code" style="font-family:{mono};font-size:40px;line-height:48px;font-weight:700;letter-spacing:12px;color:{ink};">{code}</span>
                </td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td class="pad muted" style="padding:24px 40px 0 40px;font-family:{font};font-size:14px;line-height:22px;color:{muted};">
            <strong class="ink" style="color:{ink};">Didn&#8217;t request this code?</strong> You can safely ignore this email. Someone may have typed your email address by mistake.
          </td>
        </tr>
        <tr>
          <td class="pad muted" style="padding:12px 40px 32px 40px;font-family:{font};font-size:14px;line-height:22px;color:{muted};">
            Never share this code. {product} will never ask you for it by phone, chat or email.
          </td>
        </tr>
        <tr>
          <td class="pad" style="padding:0 40px;">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td class="rule" style="border-top:1px solid {border};font-size:0;line-height:0;">&nbsp;</td></tr></table>
          </td>
        </tr>
        <tr>
          <td class="pad muted" style="padding:20px 40px 32px 40px;font-family:{font};font-size:12px;line-height:18px;color:{muted};">
            This email was sent to {recipient} because a sign-in code was requested for your {product} account.<br><br>
            {product} &middot; <a href="{origin}" style="color:{gold_text};text-decoration:none;">{site}</a>
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>
"""
