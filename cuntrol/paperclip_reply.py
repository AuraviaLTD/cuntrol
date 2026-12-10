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
# A ticket blocked or in review at the board: the projection names the issue in the card id.
OWNER_ISSUE_RE = re.compile(r"^paperclip-attention-owner_issue-([0-9a-f-]{36})$")
OWNER_EVIDENCE_RE = re.compile(r"^Paperclip issue=([0-9a-f-]{36}); status=[a-z_]+; assigneeUserId=[^;]+; owner_issue$")
APPROVAL_RE = re.compile(r"^paperclip-attention-approval-([0-9a-f-]{36})$")
APPROVAL_EVIDENCE_RE = re.compile(r"^Paperclip issue=([0-9a-f-]{36}|none); interaction/decision=([0-9a-f-]{36}); sourceKind=approval$")
DECISION_RE = re.compile(r"^paperclip-attention-decision-([0-9a-f-]{36})$")
DECISION_EVIDENCE_RE = re.compile(r"^Paperclip issue=([0-9a-f-]{36}|none); interaction/decision=([0-9a-f-]{36}); sourceKind=decision$")
# Statuses a card may close an owner ticket to, and the ones it may close from.
CLOSE_STATUSES = ("done", "cancelled")
OWNER_OPEN_STATUSES = ("blocked", "in_review")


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
    reads = (path in ("/health", "/cli-auth/me") or re.fullmatch(r"/issues/[0-9a-f-]{36}(?:/interactions|/comments)?", path)
             or re.fullmatch(r"/approvals/[0-9a-f-]{36}(?:/comments)?", path)
             or re.fullmatch(r"/decisions/[0-9a-f-]{36}", path))
    response = re.fullmatch(r"/issues/[0-9a-f-]{36}/interactions/[0-9a-f-]{36}/(?:accept|reject|respond)", path)
    approval = re.fullmatch(r"/approvals/[0-9a-f-]{36}/(?:approve|reject|comments)", path)
    decide = re.fullmatch(r"/decisions/[0-9a-f-]{36}/decide", path)
    if not ((method == "GET" and reads) or
            (method == "POST" and (response or approval or decide or re.fullmatch(r"/issues/[0-9a-f-]{36}/comments", path))) or
            # Only a status change with its comment (deliver_issue_status checks the body).
            (method == "PATCH" and re.fullmatch(r"/issues/[0-9a-f-]{36}", path))):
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
        raise ReplyError(f"Agent-System HTTP {exc.code}; der nächste Abgleich zeigt den Stand.", exc.code >= 500) from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise ReplyError("Zustellung unklar. Die Karte zeigt den Stand nach dem nächsten Abgleich.", True) from None


def _target(card):
    if card.get("visibility") != "private":
        raise ReplyError("Nur private Paperclip-Karten dürfen antworten.")
    card_id = card.get("id") or ""
    issue_match = ISSUE_RE.fullmatch(card_id)
    attention_match = ATTENTION_RE.fullmatch(card_id)
    owner_match = OWNER_ISSUE_RE.fullmatch(card_id)
    if issue_match:
        issue_id, interaction_id = _uuid(issue_match.group(1)), None
    elif owner_match:
        evidence = OWNER_EVIDENCE_RE.search(card.get("evidence") or "")
        if not evidence or _uuid(evidence.group(1)) != _uuid(owner_match.group(1)):
            raise ReplyError("Das Ticket hat keinen verifizierten Aufgabenbezug.")
        issue_id, interaction_id = _uuid(owner_match.group(1)), None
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
                # "anyone": an agent or a person may answer. The projection shows such a
                # question only once it stayed open past the CEO's chance to take it.
                or current.get("effectiveResolverPolicy") not in ("human_only", "board_only", "anyone")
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


def _board(work):
    """Run `work(board_user_id)` under one verified board identity."""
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
        return work(board_user_id)
    finally:
        _CREDENTIAL.reset(context)


def deliver(card, request_id, text, response=None):
    """Use one verified board identity; never replay an ambiguous native write."""
    validate_local_card(card)
    return _board(lambda board_user_id: _deliver(card, request_id, text, response, board_user_id))


def _owner_issue(card):
    """The owner ticket behind an owner_issue card, read back fresh."""
    if not OWNER_ISSUE_RE.fullmatch(card.get("id") or ""):
        raise ReplyError("Keine Paperclip-Ticketkarte.")
    issue_id, _ = validate_local_card(card)
    issue = _request("GET", f"/issues/{issue_id}")
    if issue.get("id") != issue_id or issue.get("companyId") != COMPANY:
        raise ReplyError("Paperclip-Aufgabe gehört nicht zur privaten Firma.")
    identifier = issue.get("identifier")
    if (not isinstance(identifier, str) or not re.fullmatch(r"AUR-\d+", identifier)
            or card.get("source_url") != f"{ORIGIN}/AUR/issues/{identifier}"):
        raise ReplyError("Die Kartenquelle stimmt nicht mit Paperclip überein.")
    return issue_id, issue


def _issue_status(card, request_id, text, status, board_user_id):
    request_id = _uuid(request_id)
    if status not in CLOSE_STATUSES:
        raise ReplyError("Dieser Ticketstatus ist über Cuntrol nicht vorgesehen.")
    if not isinstance(text, str) or not text.strip() or len(text) > 8000:
        raise ReplyError("Die Antwort muss 1 bis 8000 Zeichen enthalten.")
    issue_id, issue = _owner_issue(card)
    existing = _receipt(issue_id, request_id, board_user_id)
    if existing and issue.get("status") == status:
        return existing
    if issue.get("status") not in OWNER_OPEN_STATUSES or issue.get("assigneeUserId") != board_user_id:
        raise ReplyError("Das Ticket liegt nicht mehr bei dir. Bitte den aktuellen Stand in Paperclip prüfen.")
    # No expectedStatusVersion: Paperclip admits it only for a status-only backlog-to-todo
    # promotion (routes/issues.js, PATCH /issues/:id) and answers anything else with 422.
    # The fresh read above (still at the board, still blocked or in review) is the guard.
    payload = {"status": status, "comment": text.strip(), "commentClientRequestId": request_id}
    try:
        _request("PATCH", f"/issues/{issue_id}", payload)
    except ReplyError as exc:
        if not exc.ambiguous:
            raise
    # Read back both: the comment with our request id and the new status.
    try:
        receipt = _receipt(issue_id, request_id, board_user_id)
        current = _request("GET", f"/issues/{issue_id}")
    except ReplyError as exc:
        raise ReplyError(str(exc), True) from None
    if receipt and current.get("status") == status:
        return receipt
    raise ReplyError("Paperclip hat die Statusänderung noch nicht eindeutig bestätigt; aktuellen Stand prüfen.", True)


def deliver_issue_status(card, request_id, text, status):
    """Close an owner ticket (done or cancelled) with the owner's comment, verified by readback."""
    return _board(lambda board_user_id: _issue_status(card, request_id, text, status, board_user_id))


def validate_approval_card(card):
    if card.get("visibility") != "private":
        raise ReplyError("Nur private Paperclip-Karten dürfen antworten.")
    match = APPROVAL_RE.fullmatch(card.get("id") or "")
    evidence = APPROVAL_EVIDENCE_RE.search(card.get("evidence") or "")
    if not match or not evidence or _uuid(evidence.group(2)) != _uuid(match.group(1)):
        raise ReplyError("Die Freigabe hat keinen verifizierten Bezug.")
    approval_id = _uuid(match.group(1))
    if card.get("source_url") != f"{ORIGIN}/AUR/approvals/{approval_id}":
        raise ReplyError("Die Freigabe hat keinen passenden Paperclip-Link.")
    return approval_id


def _approval(card, request_id, text, decision, board_user_id):
    _uuid(request_id)
    if decision not in ("approve", "reject", None):
        raise ReplyError("Diese Entscheidung ist über Cuntrol nicht vorgesehen.")
    if not isinstance(text, str) or not text.strip() or len(text) > 8000:
        raise ReplyError("Die Antwort muss 1 bis 8000 Zeichen enthalten.")
    approval_id = validate_approval_card(card)
    approval = _request("GET", f"/approvals/{approval_id}")
    if approval.get("id") != approval_id or approval.get("companyId") != COMPANY:
        raise ReplyError("Die Freigabe gehört nicht zur privaten Firma.")
    target = {"approve": "approved", "reject": "rejected"}.get(decision)
    if approval.get("status") != "pending":
        if target and approval.get("status") == target and approval.get("decidedByUserId") == board_user_id:
            return f"approval:{approval_id}:{target}"
        raise ReplyError("Diese Freigabe ist nicht mehr offen. Bitte den aktuellen Stand in Paperclip prüfen.")
    if decision is None:
        before = _request("GET", f"/approvals/{approval_id}/comments")
        known = {c.get("id") for c in before} if isinstance(before, list) else set()
        try:
            created = _request("POST", f"/approvals/{approval_id}/comments", {"body": text.strip()})
            if isinstance(created, dict) and created.get("id"):
                return created["id"]
        except ReplyError as exc:
            if not exc.ambiguous:
                raise
        # No client request id on approval comments: find exactly our new comment.
        after = _request("GET", f"/approvals/{approval_id}/comments")
        mine = [c for c in after if isinstance(c, dict) and c.get("id") not in known
                and c.get("body") == text.strip()] if isinstance(after, list) else []
        if len(mine) == 1:
            return mine[0]["id"]
        raise ReplyError("Paperclip hat den Kommentar nicht eindeutig bestätigt; aktuellen Stand prüfen.", True)
    try:
        _request("POST", f"/approvals/{approval_id}/{decision}", {"decisionNote": text.strip()})
    except ReplyError as exc:
        if not exc.ambiguous:
            raise
    try:
        current = _request("GET", f"/approvals/{approval_id}")
    except ReplyError as exc:
        raise ReplyError(str(exc), True) from None
    if current.get("status") == target:
        return f"approval:{approval_id}:{target}"
    raise ReplyError("Paperclip hat die Entscheidung noch nicht eindeutig bestätigt; aktuellen Stand prüfen.", True)


def deliver_approval(card, request_id, text, decision=None):
    """Approve or reject a Paperclip approval (decision), or comment on it (None). Verified by readback."""
    return _board(lambda board_user_id: _approval(card, request_id, text, decision, board_user_id))


def validate_decision_card(card):
    """The native decision behind a decision card, and the options the owner saw."""
    if card.get("visibility") != "private":
        raise ReplyError("Nur private Paperclip-Karten dürfen antworten.")
    match = DECISION_RE.fullmatch(card.get("id") or "")
    evidence = DECISION_EVIDENCE_RE.search(card.get("evidence") or "")
    if not match or not evidence or _uuid(evidence.group(2)) != _uuid(match.group(1)):
        raise ReplyError("Die Entscheidung hat keinen verifizierten Bezug.")
    decision_id = _uuid(match.group(1))
    if card.get("source_url") != f"{ORIGIN}/AUR/decisions?decisionId={decision_id}":
        raise ReplyError("Die Entscheidung hat keinen passenden Paperclip-Link.")
    projected = card.get("paperclip_decision")
    if not isinstance(projected, dict) or not isinstance(projected.get("options"), list) or not projected["options"]:
        raise ReplyError("Die Karte zeigt keine Optionen dieser Entscheidung.")
    return decision_id, projected


def _decided_by_us(current, option_id, request_id):
    metadata = current.get("metadata") if isinstance(current.get("metadata"), dict) else {}
    return (current.get("status") == "decided" and current.get("chosenOptionId") == option_id
            and metadata.get("decideIdempotencyKey") == request_id)


def _decision(card, request_id, option_id, text):
    request_id = _uuid(request_id)
    decision_id, projected = validate_decision_card(card)
    shown = next((o for o in projected["options"] if isinstance(o, dict) and o.get("id") == option_id), None)
    if not shown:
        raise ReplyError("Diese Option steht nicht auf der Karte.")
    text = text.strip() if isinstance(text, str) else ""
    current = _request("GET", f"/decisions/{decision_id}")
    if current.get("id") != decision_id or current.get("companyId") != COMPANY:
        raise ReplyError("Die Entscheidung gehört nicht zur privaten Firma.")
    if _decided_by_us(current, option_id, request_id):
        return f"decision:{decision_id}:{option_id}"  # a retry of our own, already delivered
    if current.get("status") != "open":
        raise ReplyError("Diese Entscheidung ist nicht mehr offen. Bitte den aktuellen Stand in Paperclip prüfen.")
    # The option must still be what the owner saw: same id and same label.
    native = next((o for o in current.get("options") or [] if isinstance(o, dict) and o.get("id") == option_id), None)
    if not native or " ".join(str(native.get("label") or "").split()) != " ".join(str(shown.get("label") or "").split()):
        raise ReplyError("Die Optionen haben sich geändert. Bitte die Karte neu laden.")
    inputs = [i for i in current.get("inputs") or [] if isinstance(i, dict) and isinstance(i.get("id"), str)]
    shown_input = projected.get("input") if isinstance(projected.get("input"), dict) else None
    values = {}
    if text:
        target = next((i for i in inputs if shown_input and i["id"] == shown_input.get("id")), None)
        if not target:
            raise ReplyError("Diese Entscheidung nimmt keinen Text an. Bitte nur die Option wählen.")
        limit = target.get("maxLength") if isinstance(target.get("maxLength"), int) else 20000
        if len(text) > min(limit, 20000):
            raise ReplyError(f"Der Text ist zu lang (höchstens {min(limit, 20000)} Zeichen).")
        values[target["id"]] = text
    missing = [i.get("label") or i["id"] for i in inputs if i.get("required") and not values.get(i["id"], "").strip()]
    if missing:
        raise ReplyError("Bitte zuerst ausfüllen: " + ", ".join(missing) + ".")
    payload = {"optionId": option_id, "idempotencyKey": request_id}
    if values:
        payload["inputValues"] = values
    try:
        _request("POST", f"/decisions/{decision_id}/decide", payload)
    except ReplyError as exc:
        if not exc.ambiguous:
            raise
    try:
        current = _request("GET", f"/decisions/{decision_id}")
    except ReplyError as exc:
        raise ReplyError(str(exc), True) from None
    if _decided_by_us(current, option_id, request_id):
        return f"decision:{decision_id}:{option_id}"
    raise ReplyError("Paperclip hat die Entscheidung noch nicht eindeutig bestätigt; aktuellen Stand prüfen.", True)


def deliver_decision(card, request_id, option_id, text=""):
    """Decide a native Paperclip decision with one of its options (and the typed text as
    its input). Paperclip runs the option's effects and continues the task. Verified by readback."""
    validate_decision_card(card)
    return _board(lambda board_user_id: _decision(card, request_id, option_id, text))
