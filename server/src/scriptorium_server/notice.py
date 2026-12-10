"""The notice a member accepts before Scriptorium answers their agent: what
Scriptorium receives and records.

The server keeps the answer: which member accepted which notice text, and
when (the table notice_acceptances). Until a member has accepted the
current text, every request of theirs is refused with status 428 and
REQUIRED. A member accepts in the agent app's own dialog, where the app can
show one, so that the answer comes from the person and not from the agent;
where it cannot, the member opens a personal link (links.py) and accepts on
the page it shows. A changed text has a new id, and everyone is asked again.
"""

import hashlib
import html

import psycopg

DIALOG = """\
Welcome! Your agent conversations are not visible to Scriptorium.
We log your agent's requests (e.g., search terms) and our responses (e.g., records), for improvement.
PDFs you donate are stripped of metadata (e.g., highlights) and kept only if they match a published work (e.g., by DOI)."""

NOTICE = """\
Welcome to Scriptorium!

Your conversations with your agent are yours. They are
never transmitted to Scriptorium.

What Scriptorium does receive and record:

  • Requests your agent sends to Scriptorium (such as search terms) and
    our response, with the time, your member identifier (not your name)
    and your agent's identity. Your agent may use your own words in a
    search. Your network address is not recorded.

  • Only the server's administrators can see these records. We use them
    to understand how Scriptorium is used and to fix problems.

  • If you donate a PDF, we receive only the file and its DOI or arXiv
    ID. We remove highlights, notes and file metadata before storing it.
    The text of a donated PDF is shared with all members when its
    publication carries an open licence; otherwise it is available only
    to members who donated a PDF of the same publication. Please only
    donate items that are appropriate to share (do not donate non-public
    records). If Scriptorium is unable to reconcile a donated item with
    a public identifier, it will be discarded.

Agree by choosing Accept. You are asked once, and again if this notice
changes."""

REQUIRED = ("Scriptorium answers only after the member has accepted its notice, and this member"
            " has not accepted the current one yet. Only the member can accept it; an agent"
            " cannot accept it for them.")
LINK_MINUTES = 15


def text_id() -> str:
    """A short fingerprint of the notice text, to tell which text was accepted."""
    return hashlib.sha256(NOTICE.encode()).hexdigest()[:12]


def accepted(conn: psycopg.Connection, member: int) -> bool:
    """Whether the member has accepted the current notice text."""
    return conn.execute("SELECT 1 FROM notice_acceptances WHERE member = %s AND notice = %s",
                        (member, text_id())).fetchone() is not None


def accept(conn: psycopg.Connection, member: int, how: str) -> None:
    """Record that the member accepted the current notice text (`how`:
    dialog or link). Accepting twice keeps the first record."""
    conn.execute("INSERT INTO notice_acceptances (member, notice, how) VALUES (%s, %s, %s)"
                 " ON CONFLICT DO NOTHING", (member, text_id(), how))


# -- the page a personal link opens ---------------------------------------------

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Scriptorium: notice</title>
<style>
 body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 42rem; margin: 3rem auto; padding: 0 1rem; color: #222; }}
 pre {{ white-space: pre-wrap; font: inherit; background: #f6f6f3; padding: 1rem 1.25rem; border-radius: 6px; }}
 button {{ font: inherit; padding: .6rem 1.4rem; border: 0; border-radius: 6px; background: #1f3a93; color: #fff; cursor: pointer; }}
 p.small {{ color: #666; font-size: .9rem; }}
</style></head><body>
<h1>Scriptorium</h1>
{body}
</body></html>"""


def page_to_accept(action: str) -> str:
    """The page that shows the notice with one button; `action` is the
    address the button sends its answer to."""
    return _PAGE.format(body=(
        f"<pre>{html.escape(NOTICE)}</pre>"
        f'<form method="post" action="{html.escape(action, quote=True)}">'
        "<button type=\"submit\">Accept</button></form>"
        '<p class="small">If you do not agree, close this page. Scriptorium then does not'
        " answer your agent.</p>"))


def page_accepted() -> str:
    return _PAGE.format(body="<p>Thank you. Your acceptance is recorded. You can close this"
                             " page and return to your agent; ask it to try again.</p>")


def page_no_longer_valid() -> str:
    return _PAGE.format(body="<p>This link has been used or is no longer valid. Ask your agent"
                             " for Scriptorium again; it gives you a new link.</p>")
