"""One confirmed shared access event continues each dependent owner once."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from .actions import public_actions
from .desktop import DeliveryError


def resume_dependents(store, config, desktop, event_id):
    groups = {}
    for card in store.snapshot():
        if card.get('status') == 'Done' or not card.get('thread_id'):
            continue
        if not any(a['kind'] == 'unlock_bitwarden' for a in public_actions(card, config)):
            continue
        latest = next((r for r in card['replies'] if r['revision'] == card['revision']), None)
        if latest and latest['state'] in {'sending','unknown','delivered'}:
            continue
        groups.setdefault(card['thread_id'], []).append(card)
    body = 'Bitwarden/rbw wurde entsperrt. Bitte den davon abhängigen, bereits beauftragten nächsten Schritt weiterführen.'

    def send(group):
        thread, cards = group
        pending = []
        for card in cards:
            rid = str(uuid.uuid5(uuid.NAMESPACE_URL, f'worksignal-access:{event_id}:{card["id"]}'))
            try:
                _, fresh = store.begin_reply(rid, card['id'], card['revision'], body)
            except ValueError:
                continue  # The source or delivery changed before this action.
            if fresh:
                pending.append(rid)
        if not pending:
            return 'skipped'
        try:
            receipt = desktop.send(thread,
                'Bestätigte gemeinsame Worksignal-Zugangsaktion des Nutzers: Die lokale CLI-Bitwarden/rbw-Entsperrung war erfolgreich. '
                'Bitte den davon abhängigen bereits autorisierten Arbeitsschritt in dieser bestehenden Aufgabe fortsetzen. '
                'Prüfe zuerst, ob dein eigener rbw-Zugriff verfügbar ist. Browser-Erweiterungen, andere Profile, Passkeys und '
                'Dienst-Anmeldungen sind dadurch nicht automatisch freigegeben. Keine fremden Browserdialoge bedienen, '
                'keine bereits laufenden Schritte oder unklaren externen Effekte doppelt ausführen. '
                'Aktualisiere den vorhandenen Projektstand und entferne die erledigte Bitwarden-Abhängigkeit; andere Blocker bleiben bestehen.',
                str(uuid.uuid5(uuid.NAMESPACE_URL, f'worksignal-access:{event_id}:{thread}')))
            state = 'delivered'
        except DeliveryError as exc:
            state, receipt = ('unknown' if exc.ambiguous else 'blocked'), str(exc)
        except Exception:
            state, receipt = 'unknown', 'Fortsetzung nicht bestätigt. Vor erneutem Versand die Aufgabe prüfen.'
        for rid in pending:
            store.finish_reply(rid, state, receipt)
        return state
    with ThreadPoolExecutor(max_workers=4) as pool:
        states = list(pool.map(send, groups.items()))
    return {'delivered': states.count('delivered'), 'blocked':states.count('blocked'), 'unknown':states.count('unknown')}
