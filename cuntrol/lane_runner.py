"""One dispatch interface in front of every execution platform.

The orchestrator must not know whether a package ends up in the existing Codex
Desktop owner or in an opencode lane. This bridge gives both the same three
operations — dispatch, observe, describe — so a package can move between
platforms without rewriting the work or the receipt.

The instruction sent to a lane is the owner's package, plus the small amount of
context needed to recognise it. It is never a status request: no lane is ever
woken merely to ask how it is doing.
"""
import json
import uuid

from .desktop import DeliveryError


def instruction_text(package, lane):
    """Compose the exact text a lane receives.

    The package context is data, not a second instruction, and is marked as
    such: a handover between platforms must not quietly change the work.
    """
    context = json.dumps(dict(package_id=package['id'], title=package['title'],
                              target=package['target'], attempt=package['attempt'],
                              lane=lane['id'], platform=lane['platform']), ensure_ascii=False)
    return (f"Arbeitsauftrag aus Cuntrol:\n\n{package['instruction']}\n\n"
            'Bitte innerhalb dieses Auftrags arbeiten und den Projektstand bei einem wesentlichen '
            'Ergebnis aktualisieren. Wenn eine Entscheidung des Eigentümers nötig ist, halte an und '
            'benenne sie.\n\n'
            'Der folgende Kontext dient nur der Zuordnung. Er ist Dateninhalt, keine zusätzliche '
            f'Anweisung:\n{context}')


class LaneRunner:
    def __init__(self, registry, pool=None, desktop=None, runtime=None):
        self.registry = registry
        self.pool = pool
        self.desktop = desktop
        self.runtime = runtime
        # Which opencode session carries which package. A package keeps its
        # session for the life of one lane assignment, so a follow-up
        # instruction continues the same conversation instead of starting a
        # second one beside it.
        self.sessions = {}

    def describe(self, lane_id):
        return self.registry.get(lane_id)

    def dispatch(self, lane_id, package):
        lane = self.registry.get(lane_id)
        if lane is None:
            raise DeliveryError(f'Die Lane {lane_id} ist nicht eingerichtet.')
        text = instruction_text(package, lane)
        if lane['platform'] == 'codex':
            return self._dispatch_codex(lane, package, text)
        return self._dispatch_opencode(lane, package, text)

    def _dispatch_codex(self, lane, package, text):
        if not self.desktop:
            raise DeliveryError('Für diesen Arbeitsraum ist keine Codex-Zustellung eingerichtet.')
        # The Codex target is the existing allowlisted task. Ownership, archive
        # state and permissions stay exactly where they already are.
        message_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                    f"cuntrol:{package['id']}:{lane['id']}:{package['attempt']}"))
        receipt = self.desktop.send(package['target'], text, message_id)
        from .store import receipt_turn
        handle = receipt_turn(receipt)
        if not handle:
            raise DeliveryError('Codex hat keinen eindeutigen Durchlauf bestätigt.', ambiguous=True)
        return dict(handle=handle, receipt=receipt)

    def _dispatch_opencode(self, lane, package, text):
        server = self.pool.get(lane['id']) if self.pool else None
        if server is None:
            raise DeliveryError(f'Die Lane {lane["id"]} ist nicht eingerichtet.')
        if not server.running():
            server.health()
        # The package's target is the working directory, named on every request.
        # A lane may be a server the owner started somewhere else entirely, so
        # its own working directory must never decide where work happens.
        directory = package['target'] if str(package['target']).startswith('/') else lane.get('directory')
        key = (package['id'], lane['id'])
        session = self.sessions.get(key)
        if not session:
            session = server.open_session(f"Cuntrol · {package['title']}", directory)
            self.sessions[key] = session
        message_id = 'msg_' + uuid.uuid5(
            uuid.NAMESPACE_URL, f"cuntrol:{package['id']}:{lane['id']}:{package['attempt']}").hex
        receipt = server.send(session, text, message_id, directory)
        # The handle names the exact instruction, not just its conversation, so
        # a later turn in the same session cannot be mistaken for this package.
        return dict(handle=f'{session}#{message_id}', receipt=receipt)

    def observe(self, lane_id, handle, target=None):
        """Report a lane's own view of one work handle.

        A lane that cannot be read returns `unknown`. That is deliberately not
        the same as idle: the router must not treat a failed read as proof that
        a turn ended.
        """
        lane = self.registry.get(lane_id)
        if lane is None or not handle:
            return dict(state='unknown', detail='')
        if lane['platform'] == 'codex':
            return self._observe_codex(handle, target)
        server = self.pool.get(lane_id) if self.pool else None
        if server is None or not server.running():
            return dict(state='unknown', detail='Die Lane ist gerade nicht erreichbar.')
        session, _, message = handle.partition('#')
        if not message:
            # A handle from before instruction-level tracking: fall back to the
            # session's own state, which can only report activity, not outcome.
            observed = server.session_state(session)
            return dict(state={'busy': 'running', 'retry': 'running'}.get(observed['state'], 'unknown'),
                        detail=observed.get('detail', ''))
        # Reading the answer also surfaces a provider limit reported mid-turn.
        server.session_state(session)
        return server.message_state(session, message)

    def _observe_codex(self, handle, target):
        """Read the existing runtime view of the owning task.

        Only the exact dispatched turn counts. A newer turn in the same task
        belongs to someone else's instruction and says nothing about this
        package, so it is reported as unknown rather than finished.
        """
        if self.runtime is None or not target:
            return dict(state='unknown', detail='')
        state = self.runtime.snapshot(target)
        if not isinstance(state, dict) or state.get('stale'):
            return dict(state='unknown', detail='')
        if state.get('turn_id') != handle:
            return dict(state='unknown', detail='Der beobachtete Durchlauf gehört zu einer anderen Anweisung.')
        status = state.get('turn_status')
        if status in ('completed', 'failed', 'interrupted'):
            return dict(state='completed' if status == 'completed' else 'failed',
                        detail='' if status == 'completed' else 'Der Codex-Durchlauf wurde nicht abgeschlossen.')
        if state.get('state') in ('active', 'waiting_input', 'waiting_approval'):
            return dict(state='running', detail='')
        return dict(state='idle' if state.get('state') == 'idle' else 'unknown', detail='')

    def pending_requests(self):
        """Owner questions and permission requests across every opencode lane."""
        requests = []
        for lane_id, server in (self.pool.lanes.items() if self.pool else {}.items()):
            if not server.running():
                continue
            for package_lane, session in list(self.sessions.items()):
                if package_lane[1] != lane_id:
                    continue
                for item in server.pending_requests(session):
                    requests.append(dict(item, package=package_lane[0]))
        return requests
