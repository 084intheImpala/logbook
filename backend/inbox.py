"""The logbook's own mailbox (SMTP_USER, read over IMAP with SMTP_PASSWORD).

Two passes, each over unread mail only:
1. The IMAP_FOLDER label (a Gmail filter puts the newsletters there): each
   message becomes a pending opportunity for the admins to review, with the
   newsletter's text and links.
2. INBOX, i.e. what no filter took: test e-mails (from the logbook itself, or
   with a subject that is or starts with the word "test") are just marked
   read; anything else (replies, bounces, sign-up confirmations, a newsletter
   with no filter yet) is forwarded to the admins chosen in the admin panel
   (users.forwards_mail; every admin if none is) with the original attached.

A message is marked read only once it has been dealt with, so a failure
(the database, sending the forward) leaves it for the next round. In Gmail,
"read" belongs to the message, not the label: a newsletter read in pass 1 is
not forwarded in pass 2 even if it also sits in the inbox.
"""
import asyncio
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.config import settings
from backend.models import Opportunity, User
from backend.opportunities_fetch import html_to_text

log = logging.getLogger("uvicorn.error")

# Shown on the admin's sources page; kept in memory only. Errors are an English
# message to translate, then ": " and the details, if any (routers/opportunities.error_text).
STATUS: dict = {"checked_at": None, "error": None, "newsletters": 0, "forwarded": 0, "tests": 0}

_TEST_SUBJECT = re.compile(r"^\W*test\b", re.IGNORECASE)


def connect():
    """A logged-in IMAP connection (tests replace this)."""
    conn = imaplib.IMAP4_SSL(settings.IMAP_HOST, timeout=30)
    conn.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
    return conn


def _folder(name: str) -> str:
    return f'"{name}"' if " " in name and not name.startswith('"') else name


def unread(conn, folder: str) -> list[tuple[bytes, EmailMessage]] | None:
    """The unread messages in `folder`, without marking them read; None if there is no such folder."""
    status, _ = conn.select(_folder(folder))
    if status != "OK":
        return None
    status, data = conn.uid("SEARCH", None, "UNSEEN")
    if status != "OK":
        raise RuntimeError(f"Could not search {folder}")
    messages = []
    for uid in (data[0] or b"").split():
        status, parts = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
        if status == "OK" and raw:
            messages.append((uid, message_from_bytes(raw, policy=policy.default)))
    return messages


def mark_read(conn, uid: bytes) -> None:
    conn.uid("STORE", uid, "+FLAGS", "(\\Seen)")


def body_text(msg: EmailMessage) -> str:
    """A message's text, from its plain part or else its HTML (links kept as <https://…>)."""
    plain = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    try:
        if html is not None:
            return html_to_text(html.get_content(), keep_links=True)
        if plain is not None:
            return plain.get_content().strip()
    except (LookupError, UnicodeDecodeError):   # unknown charset: give up on the body
        pass
    return ""


def sender(msg: EmailMessage) -> tuple[str, str]:
    """(name, address) of who sent it, the address in lower case."""
    name, address = parseaddr(str(msg.get("From", "")))
    return name, address.lower()


def is_test(msg: EmailMessage) -> bool:
    """Sent by the logbook itself, or a subject that is or starts with the word "test"."""
    return (sender(msg)[1] == settings.SMTP_USER.lower()
            or bool(_TEST_SUBJECT.match(str(msg.get("Subject", "")))))


@dataclass
class Newsletter:
    external_id: str
    title: str
    organiser: str | None
    text: str


def newsletter(msg: EmailMessage) -> Newsletter:
    name, address = sender(msg)
    subject = " ".join(str(msg.get("Subject", "")).split()) or "(no subject)"
    message_id = str(msg.get("Message-ID", "")).strip() or f"{address}|{msg.get('Date', '')}|{subject}"
    return Newsletter(external_id=f"mail:{message_id}"[:500], title=subject[:300],
                      organiser=(name or address or None) and (name or address)[:200],
                      text=body_text(msg)[:100_000])


async def forward_to(db: AsyncSession) -> list[str]:
    """The addresses of the admins chosen to get the forwarded e-mail (users.forwards_mail);
    of every admin when none is chosen (or none of the chosen has an address)."""
    admins = (await db.execute(select(User).where(User.is_admin.is_(True), User.email.is_not(None))
                               .order_by(User.id))).scalars().all()
    admins = [a for a in admins if a.email.strip()]
    chosen = [a for a in admins if a.forwards_mail]
    return [a.email.strip() for a in (chosen or admins)]


def _forward_body(msg: EmailMessage) -> str:
    name, address = sender(msg)
    who = f"{name} <{address}>" if name else address
    return f"""\
Esta mensagem chegou à caixa do logbook ({settings.SMTP_USER}) e não é uma newsletter de oportunidades
nem um teste, por isso é reencaminhada para os administradores. A original vai em anexo;
responder a este e-mail responde a quem a enviou.

This message reached the logbook's mailbox ({settings.SMTP_USER}) and is neither an opportunities
newsletter nor a test, so it is forwarded to the admins. The original is attached; replying to
this e-mail replies to its sender.

From: {who}
Date: {msg.get('Date', '')}
Subject: {msg.get('Subject', '')}

{body_text(msg)[:3000]}

— CTN Logbook
"""


async def check(db: AsyncSession) -> dict:
    """Read the mailbox once; what was done (also kept in STATUS)."""
    from backend.email_utils import send_email
    done = {"newsletters": 0, "forwarded": 0, "tests": 0, "error": None}
    if not settings.SMTP_PASSWORD:
        done["error"] = "No mailbox password (SMTP_PASSWORD) is set."
        STATUS.update(done, checked_at=datetime.now())
        return done
    conn = None
    try:
        conn = await asyncio.to_thread(connect)

        # 1. Newsletters
        messages = await asyncio.to_thread(unread, conn, settings.IMAP_FOLDER)
        if messages is None:
            done["error"] = "There is no label for newsletters in the mailbox yet."
            messages = []
        for uid, msg in messages:
            item = newsletter(msg)
            seen = await db.execute(select(Opportunity.id).where(
                Opportunity.from_newsletter.is_(True), Opportunity.external_id == item.external_id))
            if seen.first() is None:
                db.add(Opportunity(title=item.title, organiser=item.organiser, kind="other", status="pending",
                                   from_newsletter=True, external_id=item.external_id, raw_text=item.text))
                await db.commit()
                done["newsletters"] += 1
            await asyncio.to_thread(mark_read, conn, uid)

        # 2. Everything else in the inbox
        messages = await asyncio.to_thread(unread, conn, "INBOX") or []
        recipients = await forward_to(db) if messages else []
        for uid, msg in messages:
            if is_test(msg):
                await asyncio.to_thread(mark_read, conn, uid)
                done["tests"] += 1
                continue
            if not recipients:
                done["error"] = "No admin has an e-mail address to forward the inbox to."
                break
            subject = " ".join(str(msg.get("Subject", "")).split())
            try:
                for to in recipients:
                    await send_email(to, f"Fwd: {subject}"[:250], _forward_body(msg), attach=msg,
                                     reply_to=str(msg.get("Reply-To") or msg.get("From") or "") or None)
            except Exception as exc:
                log.warning("Could not forward %r to the admins: %s", subject, exc)
                done["error"] = f"Could not forward an e-mail: {exc}"
                continue   # left unread: tried again next round
            await asyncio.to_thread(mark_read, conn, uid)
            log_activity(db, None, "mail_forwarded", (subject or "(no subject)")[:200],
                         detail=f"{sender(msg)[1]} → {', '.join(recipients)}")
            await db.commit()
            done["forwarded"] += 1
    except Exception as exc:
        log.warning("Could not read the mailbox: %s", exc)
        done["error"] = f"Could not read the mailbox: {exc}"
    finally:
        if conn is not None:
            try:
                await asyncio.to_thread(conn.logout)
            except Exception:
                pass
    STATUS.update(done, checked_at=datetime.now())
    return done
