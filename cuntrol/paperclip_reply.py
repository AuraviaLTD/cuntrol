"""Narrow owner reply transport for the authenticated private Cuntrol server.

This module has no listener or agent key. Only Cuntrol's session, CSRF and card
revision gate may call ``deliver``. The local Paperclip board identity is used
only on this fixed host and company after a fresh target/interaction readback.
"""
import json
import re
import uuid
from contextvars import ContextVar

if __package__:
    from .paperclip_auth import load_board_credential
else:
    from paperclip_auth import load_board_credential

_CREDENTIAL = ContextVar("paperclip_board_credential", default=None)
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

API = "http://127.0.0.1:3100/api"
COMPANY = "cdc74cb6-6a30-445d-a705-7ddc27cd22e0"
ORIGIN = "https://paperclip.auravia.ltd"
ISSUE_RE = re.compile(r"^paperclip-issue-([0-9a-f-]{36})$")
ATTENTION_RE = re.compile(r"^paperclip-attention-issue_thread_interaction-([0-9a-f-]{36})$")
EVIDENCE_RE = re.compile(r"^Paperclip issue=([0-9a-f-]{36}); interaction/decision=([0-9a-f-]{36}); sourceKind=issue_thread_interaction$")


class ReplyError(Exception):
    def __init__(self, message, ambiguous=False):
        super().__init__(message)
        self.ambiguous = ambiguous


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (TypeError, ValueError, AttributeError):
        raise ReplyError("Ungültige Paperclip-Kennung.") from None


def _request(method, path, body=None):
    reads = path in ("/health", "/cli-auth/me") or re.fullmatch(r"/issues/[0-9a-f-]{36}(?:/interactions|/comments)?", path)
    response = re.fullmatch(r"/issues/[0-9a-f-]{36}/interactions/[0-9a-f-]{36}/(?:accept|reject|respond)", path)
    if not ((method == "GET" and reads) or
            (method == "POST" and (response or re.fullmatch(r"/issues/[0-9a-f-]{36}/comments", path)))):
        raise ReplyError("Ungültiger Paperclip-Pfad.")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    credential = _CREDENTIAL.get()
    if credential is not None:
        headers["Authorization"] = "Bearer " + credential["token"]
    request = Request(API + path, data=data, method=method, headers=headers)
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000 or response.status < 200 or response.status >= 300:
                raise ReplyError("Paperclip hat die Antwort nicht bestätigt.", True)
            return json.loads(raw)
    except HTTPError as exc:
        # A 4xx is a definite rejection. Server/network errors have unknown effect.
        raise ReplyError(f"Paperclip HTTP {exc.code}; aktuellen Stand prüfen.", exc.code >= 500) from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise ReplyError("Paperclip-Zustellung unklar; aktuellen Stand prüfen.", True) from None


def _target(card):
    if card.get("visibility") != "private":
        raise ReplyError("Nur private Paperclip-Karten dürfen antworten.")
    card_id = card.get("id") or ""
    issue_match = ISSUE_RE.fullmatch(card_id)
    attention_match = ATTENTION_RE.fullmatch(card_id)
    if issue_match:
        issue_id, interaction_id = _uuid(issue_match.group(1)), None
    elif attention_match:
        interaction_id = _uuid(attention_match.group(1))
        evidence = EVIDENCE_RE.search(card.get("evidence") or "")
        if not evidence or _uuid(evidence.group(2)) != interaction_id:
            raise ReplyError("Die Entscheidung hat keinen verifizierten Aufgabenbezug.")
        issue_id = _uuid(evidence.group(1))
    else:
        raise ReplyError("Keine Paperclip-Antwortkarte.")
    return issue_id, interaction_id


def validate_local_card(card):
    """Reject malformed or non-private cards before creating a reply receipt."""
    issue_id, interaction_id = _target(card)
    source = card.get("source_url") or ""
    if not isinstance(source, str) or not source.startswith(ORIGIN + "/AUR/issues/AUR-"):
        raise ReplyError("Die Karte hat keinen nativen Paperclip-Ziellink.")
    if interaction_id and not source.endswith("#interaction-" + interaction_id):
        raise ReplyError("Die Entscheidung hat keinen passenden Paperclip-Link.")
    return issue_id, interaction_id


def _receipt(issue_id, request_id, board_user_id="local-board"):
    comments = _request("GET", f"/issues/{issue_id}/comments")
    if not isinstance(comments, list):
        raise ReplyError("Paperclip-Kommentarreadback fehlt.", True)
    matches = [c for c in comments if c.get("clientRequestId") == request_id]
    if len(matches) == 1 and matches[0].get("authorUserId") == board_user_id:
        return matches[0].get("id")
    if matches:
        raise ReplyError("Paperclip-Receipt ist nicht eindeutig.", True)
    return None


def _deliver(card, request_id, text, response, board_user_id):
    """Return a verified comment ID; never replay an ambiguous POST."""
    request_id = _uuid(request_id)
    if not isinstance(text, str) or not text.strip() or len(text) > 8000:
        raise ReplyError("Die Antwort muss 1 bis 8000 Zeichen enthalten.")
    issue_id, interaction_id = validate_local_card(card)
    issue = _request("GET", f"/issues/{issue_id}")
    if issue.get("id") != issue_id or issue.get("companyId") != COMPANY:
        raise ReplyError("Paperclip-Aufgabe gehört nicht zur privaten Firma.")
    identifier = issue.get("identifier")
    if not isinstance(identifier, str) or not re.fullmatch(r"AUR-\d+", identifier):
        raise ReplyError("Ungültige Paperclip-Aufgabe.")
    canonical = f"{ORIGIN}/AUR/issues/{identifier}"
    source = card.get("source_url") or ""
    if source != canonical and not (interaction_id and source == f"{canonical}#interaction-{interaction_id}"):
        raise ReplyError("Die Kartenquelle stimmt nicht mit Paperclip überein.")
    if interaction_id:
        interactions = _request("GET", f"/issues/{issue_id}/interactions")
        if not isinstance(interactions, list):
            raise ReplyError("Paperclip-Entscheidungsreadback fehlt.")
        current = next((i for i in interactions if i.get("id") == interaction_id), None)
        if (not current or current.get("issueId") != issue_id or current.get("status") != "pending"
                or current.get("companyId") != COMPANY
                or current.get("kind") not in ("ask_user_questions", "request_confirmation")
                or current.get("effectiveResolverPolicy") not in ("human_only", "board_only")
                or current.get("addresseeAgentId") or current.get("addresseeUserId") not in (None, board_user_id)):
            raise ReplyError("Diese Entscheidung ist nicht mehr als Nutzerantwort offen.")
        if response is not None:
            from .paperclip_response import deliver_response
            return deliver_response(card, current, text, response, _request, board_user_id=board_user_id)
    elif issue.get("status") == "cancelled":
        raise ReplyError("Diese Aufgabe wurde zurückgenommen.")
    if response is not None:
        raise ReplyError("Keine native Paperclip-Entscheidung auf dieser Karte.")
    existing = _receipt(issue_id, request_id, board_user_id)
    if existing:
        return existing
    payload = {"body": text.strip(), "clientRequestId": request_id}
    if issue.get("status") == "done":
        payload["resume"] = True
    try:
        _request("POST", f"/issues/{issue_id}/comments", payload)
    except ReplyError as exc:
        if not exc.ambiguous:
            raise
        try:
            receipt = _receipt(issue_id, request_id, board_user_id)
        except ReplyError:
            raise exc from None
        if receipt:
            return receipt
        raise
    try:
        receipt = _receipt(issue_id, request_id, board_user_id)
    except ReplyError as exc:
        raise ReplyError(str(exc), True) from None
    if not receipt:
        raise ReplyError("Paperclip hat noch keinen eindeutigen Kommentar-Receipt.", True)
    return receipt


def deliver(card, request_id, text, response=None):
    """Use one verified board identity; never replay an ambiguous native write."""
    validate_local_card(card)
    try:
        credential = load_board_credential()
    except (OSError, ValueError):
        raise ReplyError("Paperclip-Anmeldung ist nicht korrekt eingerichtet.") from None
    context = _CREDENTIAL.set(credential)
    try:
        board_user_id = "local-board"
        if credential is not None:
            health = _request("GET", "/health")
            if (health.get("deploymentExposure") != "private"
                    or health.get("deploymentMode") not in ("local_trusted", "authenticated")):
                raise ReplyError("Private Paperclip-Anmeldung ist nicht verfügbar.")
            identity = _request("GET", "/cli-auth/me")
            if (not isinstance(identity, dict) or identity.get("source") != "board_key"
                    or identity.get("userId") != credential["user_id"]
                    or not isinstance(identity.get("companyIds"), list)
                    or COMPANY not in identity["companyIds"]):
                raise ReplyError("Paperclip-Anmeldung passt nicht zum vorgesehenen Nutzer und Projekt.")
            board_user_id = identity["userId"]
        return _deliver(card, request_id, text, response, board_user_id)
    finally:
        _CREDENTIAL.reset(context)
