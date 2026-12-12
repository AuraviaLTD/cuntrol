"""Deterministic routing of work packages across execution lanes.

The router is ordinary code. Choosing a lane, noticing an exhausted
subscription, deduplicating and keeping receipts never invokes a model, so the
orchestrator keeps working precisely when one platform's credits are gone —
the failure that stops an agent-hosted coordinator.

Three invariants carry the whole design:

* **One writer per target.** A package works on a target (a checkout, a board,
  an account). A durable lease binds that target to exactly one lane. A second
  lane can only receive work after the lease is released.
* **Dispatch once.** Every dispatch has a durable unique key. A restart, a
  double click or a repeated tick cannot produce a second turn.
* **Ambiguity stops automation.** An unconfirmed send is never repeated and
  never reassigned. The package waits for the owner with the exact evidence.

Failover is automatic: when the assigned lane reports an observed limit, the
next eligible lane receives the same package without asking. It is automatic
only where it is provably safe — a lane whose turn may still be running is
reconciled first, because two writers in one checkout corrupt work far worse
than a pause.
"""
import json
import sqlite3
import time
import uuid

from .desktop import DeliveryError
from .lanes import eligible

TERMINAL = ('completed', 'failed', 'rejected', 'superseded')
LIVE = ('sending', 'accepted', 'running')
MAX_INSTRUCTION = 8000
MAX_PACKAGES = 500

STATE_LABELS = {
    'queued': 'Wartet auf eine Lane',
    'dispatched': 'An eine Lane übergeben',
    'running': 'Wird bearbeitet',
    'needs_reconcile': 'Zustellung unklar — bitte prüfen',
    'blocked': 'Keine Lane verfügbar',
    'done': 'Abgeschlossen',
    'failed': 'Fehlgeschlagen',
}


def _text(value, limit, field):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f'{field} fehlt oder ist zu lang.')
    return value.strip()


class Orchestrator:
    def __init__(self, store, runner=None):
        self.store = store
        self.runner = runner
        with store.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS packages(
                id TEXT PRIMARY KEY, target TEXT, title TEXT, instruction TEXT,
                capability TEXT, state TEXT, lane TEXT, note TEXT, source TEXT,
                created REAL, updated REAL);
              CREATE TABLE IF NOT EXISTS dispatches(
                id TEXT PRIMARY KEY, package TEXT, lane TEXT, attempt INTEGER,
                state TEXT, handle TEXT, receipt TEXT, note TEXT, at REAL,
                UNIQUE(package, lane, attempt));
              CREATE TABLE IF NOT EXISTS leases(
                target TEXT PRIMARY KEY, lane TEXT, package TEXT, dispatch TEXT, at REAL);
            ''')
            # Project membership was added after the first packages existed.
            # Extend in place so an existing workspace keeps its history.
            if 'project' not in {row['name'] for row in db.execute('PRAGMA table_info(packages)')}:
                db.execute('ALTER TABLE packages ADD COLUMN project TEXT')
            # A process that died mid-dispatch left a send whose outcome nobody
            # observed. It is ambiguous by definition and must not be repeated.
            interrupted = db.execute("SELECT package FROM dispatches WHERE state='sending'").fetchall()
            db.execute("UPDATE dispatches SET state='unknown',note=? WHERE state='sending'",
                       ('Die Zustellung wurde beim Neustart unterbrochen.',))
            for row in interrupted:
                db.execute("UPDATE packages SET state='needs_reconcile',note=?,updated=? WHERE id=?",
                           ('Ein Neustart unterbrach die Zustellung. Bitte den Stand der Lane prüfen.',
                            time.time(), row['package']))

    # ---- durable work packages --------------------------------------------

    def submit(self, package_id, target, title, instruction, capability='write', source='', project=''):
        """Register one package. Re-submitting the same ID never forks work."""
        package_id = str(uuid.UUID(str(package_id)))
        target = _text(target, 200, 'Das Arbeitsziel')
        title = _text(title, 200, 'Der Titel')
        instruction = _text(instruction, MAX_INSTRUCTION, 'Die Anweisung')
        if capability not in ('read', 'write'):
            raise ValueError('capability muss "read" oder "write" sein.')
        if not isinstance(project, str) or len(project) > 200:
            raise ValueError('Der Projektname ist zu lang.')
        project = project.strip()
        now = time.time()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM packages WHERE id=?', (package_id,)).fetchone()
            if existing:
                if (existing['target'], existing['instruction']) != (target, instruction):
                    raise ValueError('Diese Paket-ID wurde bereits für eine andere Arbeit verwendet.')
                return dict(existing)
            if db.execute('SELECT COUNT(*) FROM packages').fetchone()[0] >= MAX_PACKAGES:
                raise ValueError('Es sind bereits sehr viele Pakete registriert.')
            db.execute('INSERT INTO packages(id,target,title,instruction,capability,state,lane,note,'
                       'source,project,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (package_id, target, title, instruction, capability, 'queued', None,
                        '', source[:200], project, now, now))
            return dict(db.execute('SELECT * FROM packages WHERE id=?', (package_id,)).fetchone())

    def finish(self, package_id, state, note=''):
        if state not in ('done', 'failed'):
            raise ValueError('Ein Paket wird als "done" oder "failed" abgeschlossen.')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE packages SET state=?,note=?,updated=? WHERE id=?',
                       (state, note[:500], time.time(), package_id))
            db.execute("UPDATE dispatches SET state='superseded' WHERE package=? AND state IN ('accepted','running')",
                       (package_id,))
            db.execute('DELETE FROM leases WHERE package=?', (package_id,))

    def reconciled(self, package_id, outcome):
        """Record the owner's finding about an ambiguous dispatch.

        `resume` means the earlier send did not produce work and the package may
        be routed again. `completed` means it did and the package is finished.
        Only the owner can establish this; the router never guesses.
        """
        if outcome not in ('resume', 'completed'):
            raise ValueError('Die Klärung muss "resume" oder "completed" sein.')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM packages WHERE id=?', (package_id,)).fetchone()
            if not row or row['state'] != 'needs_reconcile':
                raise ValueError('Für dieses Paket ist keine Klärung offen.')
            now = time.time()
            db.execute("UPDATE dispatches SET state=? WHERE package=? AND state='unknown'",
                       ('rejected' if outcome == 'resume' else 'completed', package_id))
            db.execute('DELETE FROM leases WHERE package=?', (package_id,))
            if outcome == 'resume':
                db.execute("UPDATE packages SET state='queued',lane=NULL,note=?,updated=? WHERE id=?",
                           ('Nach deiner Prüfung erneut eingeplant.', now, package_id))
            else:
                db.execute("UPDATE packages SET state='done',note=?,updated=? WHERE id=?",
                           ('Von dir als erledigt bestätigt.', now, package_id))

    # ---- routing -----------------------------------------------------------

    def _live_dispatch(self, db, package_id):
        return db.execute('SELECT * FROM dispatches WHERE package=? AND state IN '
                          "('sending','accepted','running','unknown') ORDER BY attempt DESC LIMIT 1",
                          (package_id,)).fetchone()

    def plan(self, lanes):
        """Decide what should happen now, without performing anything.

        Returned as explicit decisions so the same logic can be tested, shown in
        the overview and executed, and so a dry run never touches a lane.
        """
        decisions = []
        with self.store.db() as db:
            packages = db.execute("SELECT * FROM packages WHERE state NOT IN ('done','failed') "
                                  'ORDER BY created').fetchall()
            for package in packages:
                decision = self._plan_one(db, package, lanes)
                if decision:
                    decisions.append(decision)
        return decisions

    def _plan_one(self, db, package, lanes):
        if package['state'] == 'needs_reconcile':
            return None
        live = self._live_dispatch(db, package['id'])
        if live and live['state'] == 'unknown':
            return dict(action='reconcile', package=package['id'], lane=live['lane'],
                        reason='Eine frühere Zustellung wurde nicht bestätigt.')
        assigned = package['lane']
        ranked = eligible(lanes, package['capability'], assigned)
        current = next((lane for lane in lanes if lane['id'] == assigned), None)
        if live and live['state'] in LIVE:
            # Work is out with a lane. Leave it alone unless that lane's own
            # capacity collapsed; even then the turn must be proven over first.
            if current and current['capacity']['state'] in ('exhausted', 'offline') and ranked:
                return dict(action='failover', package=package['id'], lane=ranked[0]['id'],
                            previous=assigned, dispatch=live['id'], handle=live['handle'],
                            target=package['target'],
                            reason=f"Die Lane {assigned} meldet: {current['capacity']['reason']}")
            return None
        if not ranked:
            return dict(action='block', package=package['id'],
                        reason='Keine Lane hat gerade freies Kontingent für diese Arbeit.')
        holder = db.execute('SELECT * FROM leases WHERE target=?', (package['target'],)).fetchone()
        if holder and holder['package'] != package['id']:
            return dict(action='wait', package=package['id'], reason=
                        f"Das Ziel {package['target']} wird gerade von einem anderen Paket bearbeitet.")
        return dict(action='dispatch', package=package['id'], lane=ranked[0]['id'],
                    previous=assigned, reason='' if not assigned else
                    f'Neue Lane nach {assigned}.')

    def tick(self, lanes):
        """Apply at most one decision per call, newest evidence first.

        One action per pass keeps every dispatch observable and stops a burst of
        reroutes when several lanes change state at once.
        """
        changed = False
        for decision in self.plan(lanes):
            if decision['action'] in ('wait',):
                continue
            if decision['action'] == 'block':
                changed |= self._note(decision['package'], 'blocked', decision['reason'])
                continue
            if decision['action'] == 'reconcile':
                changed |= self._note(decision['package'], 'needs_reconcile', decision['reason'])
                continue
            if decision['action'] == 'failover' and not self._release(decision):
                changed = True
                continue
            self._dispatch(decision)
            return True
        return changed

    def _note(self, package_id, state, note):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT state,note FROM packages WHERE id=?', (package_id,)).fetchone()
            if not row or (row['state'] == state and row['note'] == note[:500]):
                return False
            db.execute('UPDATE packages SET state=?,note=?,updated=? WHERE id=?',
                       (state, note[:500], time.time(), package_id))
            return True

    def _release(self, decision):
        """Prove the previous lane's turn is over before handing the target on.

        This is the one place where automatic failover is allowed to stop. An
        exhausted lane usually answers, so the check normally succeeds within a
        tick; when it cannot, the package becomes the owner's decision instead
        of a second writer in the same checkout.
        """
        observed = (self.runner.observe(decision['previous'], decision.get('handle'), decision.get('target'))
                    if self.runner else None)
        state = (observed or {}).get('state')
        if state in ('idle', 'completed', 'failed'):
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("UPDATE dispatches SET state='superseded',note=? WHERE id=?",
                           (f"Übergabe an {decision['lane']}, vorheriger Durchlauf beendet.", decision['dispatch']))
                db.execute('DELETE FROM leases WHERE dispatch=?', (decision['dispatch'],))
            return True
        self._note(decision['package'], 'needs_reconcile',
                   f"Die Lane {decision['previous']} hat kein Kontingent mehr, ihr Durchlauf ist aber nicht "
                   'nachweislich beendet. Es wurde keine zweite Lane gestartet.')
        return False

    def _dispatch(self, decision):
        package_id, lane_id = decision['package'], decision['lane']
        now = time.time()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            package = db.execute('SELECT * FROM packages WHERE id=?', (package_id,)).fetchone()
            if not package or package['state'] in ('done', 'failed', 'needs_reconcile'):
                return
            attempt = (db.execute('SELECT MAX(attempt) FROM dispatches WHERE package=? AND lane=?',
                                  (package_id, lane_id)).fetchone()[0] or 0) + 1
            dispatch_id = str(uuid.uuid4())
            holder = db.execute('SELECT * FROM leases WHERE target=?', (package['target'],)).fetchone()
            if holder and holder['package'] != package_id:
                return
            # The lease is taken before the send. A crash in between leaves the
            # target held by a dispatch recorded as `sending`, which the next
            # start converts to ambiguous rather than free.
            db.execute('INSERT INTO dispatches VALUES(?,?,?,?,?,?,?,?,?)',
                       (dispatch_id, package_id, lane_id, attempt, 'sending', '', '', '', now))
            db.execute('INSERT OR REPLACE INTO leases VALUES(?,?,?,?,?)',
                       (package['target'], lane_id, package_id, dispatch_id, now))
            db.execute('UPDATE packages SET lane=?,state=?,note=?,updated=? WHERE id=?',
                       (lane_id, 'dispatched', decision.get('reason', '')[:500], now, package_id))
            instruction, title, target = package['instruction'], package['title'], package['target']
        try:
            result = self.runner.dispatch(lane_id, dict(id=package_id, title=title, target=target,
                                                        instruction=instruction, attempt=attempt))
            self._accept(dispatch_id, package_id, result)
        except DeliveryError as exc:
            self._reject(dispatch_id, package_id, exc)
        except Exception:
            self._reject(dispatch_id, package_id,
                         DeliveryError('Die Zustellung wurde nicht bestätigt.', ambiguous=True))

    def _accept(self, dispatch_id, package_id, result):
        handle = (result or {}).get('handle')
        receipt = (result or {}).get('receipt', '')
        now = time.time()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not isinstance(handle, str) or not handle:
                # A send without an exact work handle proves nothing was started
                # and nothing was not started.
                db.execute("UPDATE dispatches SET state='unknown',note=? WHERE id=?",
                           ('Die Lane hat keinen eindeutigen Arbeitsnachweis geliefert.', dispatch_id))
                db.execute("UPDATE packages SET state='needs_reconcile',note=?,updated=? WHERE id=?",
                           ('Die Lane hat den Start nicht eindeutig bestätigt. Bitte dort prüfen.', now, package_id))
                return
            db.execute("UPDATE dispatches SET state='accepted',handle=?,receipt=?,at=? WHERE id=?",
                       (handle, receipt, now, dispatch_id))
            db.execute("UPDATE packages SET state='running',note=?,updated=? WHERE id=?",
                       ('', now, package_id))

    def _reject(self, dispatch_id, package_id, exc):
        now = time.time()
        ambiguous = getattr(exc, 'ambiguous', False)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE dispatches SET state=?,note=?,at=? WHERE id=?',
                       ('unknown' if ambiguous else 'rejected', str(exc)[:500], now, dispatch_id))
            if ambiguous:
                db.execute("UPDATE packages SET state='needs_reconcile',note=?,updated=? WHERE id=?",
                           (str(exc)[:500], now, package_id))
            else:
                # A refused send started nothing. The target is free and the
                # next tick may try the next lane.
                db.execute('DELETE FROM leases WHERE dispatch=?', (dispatch_id,))
                db.execute("UPDATE packages SET state='queued',note=?,updated=? WHERE id=?",
                           (str(exc)[:500], now, package_id))

    def observe(self, lanes):
        """Fold each running dispatch's own lane state back into the package."""
        changed = False
        with self.store.db() as db:
            rows = db.execute("SELECT d.*,p.target FROM dispatches d JOIN packages p ON p.id=d.package "
                              "WHERE d.state IN ('accepted','running')").fetchall()
        for row in rows:
            observed = self.runner.observe(row['lane'], row['handle'], row['target']) if self.runner else None
            state = (observed or {}).get('state')
            if state not in ('completed', 'failed', 'running', 'idle'):
                continue
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if state == 'running' and row['state'] != 'running':
                    db.execute("UPDATE dispatches SET state='running' WHERE id=?", (row['id'],))
                    changed = True
                elif state in ('completed', 'failed'):
                    db.execute('UPDATE dispatches SET state=?,note=? WHERE id=?',
                               (state, (observed.get('detail') or '')[:500], row['id']))
                    db.execute('DELETE FROM leases WHERE dispatch=?', (row['id'],))
                    db.execute('UPDATE packages SET state=?,note=?,updated=? WHERE id=?',
                               ('done' if state == 'completed' else 'failed',
                                (observed.get('detail') or '')[:500], time.time(), row['package']))
                    changed = True
        return changed

    def lane_quiet(self, lane_id):
        """Return why `lane_id` must not be restarted now, or None.

        An account switch restarts the runtime behind a lane. That is only safe
        when no dispatched turn may still be running there: an unconfirmed send
        blocks, and a live dispatch blocks until the lane itself reports that
        turn over. A failed read is not proof of an ended turn.
        """
        with self.store.db() as db:
            rows = db.execute("SELECT d.*,p.target FROM dispatches d JOIN packages p ON p.id=d.package "
                              "WHERE d.lane=? AND d.state IN ('sending','accepted','running','unknown')",
                              (lane_id,)).fetchall()
        for row in rows:
            if row['state'] in ('sending', 'unknown'):
                return 'Eine Zustellung an diese Lane ist noch ungeklärt.'
            observed = self.runner.observe(lane_id, row['handle'], row['target']) if self.runner else None
            if (observed or {}).get('state') not in ('idle', 'completed', 'failed'):
                return 'Ein Durchlauf auf dieser Lane ist nicht nachweislich beendet.'
        return None

    # ---- projection --------------------------------------------------------

    def snapshot(self, lanes=None):
        with self.store.db() as db:
            packages = [dict(row) for row in db.execute('SELECT * FROM packages ORDER BY created')]
            dispatches = [dict(row) for row in db.execute('SELECT * FROM dispatches ORDER BY at')]
            leases = [dict(row) for row in db.execute('SELECT * FROM leases')]
        by_package = {}
        for item in dispatches:
            by_package.setdefault(item['package'], []).append(item)
        for package in packages:
            package['label'] = STATE_LABELS.get(package['state'], package['state'])
            package['dispatches'] = by_package.get(package['id'], [])[-5:]
            package['attempts'] = len(by_package.get(package['id'], []))
            # The instruction can hold private planning detail; the overview
            # shows what is needed to recognise the package, not its content.
            package.pop('instruction', None)
        return dict(packages=packages, leases=leases,
                    lanes=lanes if lanes is not None else [],
                    states=STATE_LABELS)
