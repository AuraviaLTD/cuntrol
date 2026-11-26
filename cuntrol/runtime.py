"""Read-only projections of the existing Desktop owner's live stream.

No history is persisted, no task is opened and no model is invoked. A bounded
working copy retains only recent visible items to apply versioned IPC patches.
"""
import copy
import hashlib
import json
import re
import socket
import threading
import time
import uuid

from .desktop import DeliveryError, TransportUnavailable

REQUEST_METHODS = {
    'item/tool/requestUserInput': ('user_input', 'thread-follower-submit-user-input'),
    'item/commandExecution/requestApproval': ('command_approval', 'thread-follower-command-approval-decision'),
    'item/fileChange/requestApproval': ('file_approval', 'thread-follower-file-approval-decision'),
    'item/permissions/requestApproval': ('permissions', 'thread-follower-permissions-request-approval-response'),
    'mcpServer/elicitation/request': ('mcp_elicitation', 'thread-follower-submit-mcp-server-elicitation-response'),
}
ROOT_KEYS = {'id', 'hostId', 'resumeState', 'threadRuntimeStatus', 'requests', 'turns',
             'turnHistory', 'latestTokenUsageInfo', 'updatedAt'}
MAX_OWNERS = 32
MAX_CACHE_BYTES = 32 * 1024 * 1024


def text(value, limit=6000):
    return value[:limit] if isinstance(value, str) else ''


def request_revision(request):
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def normalize_request(request):
    if not isinstance(request, dict) or type(request.get('id')) not in (str, int):
        return None
    params = request.get('params')
    if not isinstance(params, dict):
        return None
    kind, _ = REQUEST_METHODS.get(request.get('method'), ('unsupported', None))
    result = dict(id=str(request['id']), revision=request_revision(request), kind=kind,
                  turn_id=params.get('turnId') if isinstance(params.get('turnId'), str) else None,
                  title={'user_input': 'Rückfrage', 'command_approval': 'Befehl freigeben',
                         'file_approval': 'Dateiänderung freigeben', 'permissions': 'Zugriff freigeben',
                         'mcp_elicitation': 'Bestätigung erforderlich'}.get(kind, 'In Codex beantworten'),
                  details=text(params.get('reason') or params.get('message')), questions=[], choices=[], can_respond=False)
    if kind == 'user_input':
        questions = params.get('questions')
        if not isinstance(questions, list) or not 1 <= len(questions) <= 10:
            return result
        for question in questions:
            if not isinstance(question, dict) or not isinstance(question.get('id'), str):
                return result
            options = question.get('options') or []
            if not isinstance(options, list):
                return result
            result['questions'].append(dict(id=question['id'], header=text(question.get('header'), 100),
                question=text(question.get('question'), 3000), isSecret=bool(question.get('isSecret')),
                options=[dict(label=text(o.get('label'), 300), description=text(o.get('description'), 1000))
                         for o in options[:20] if isinstance(o, dict) and isinstance(o.get('label'), str)]))
        result['can_respond'] = len(result['questions']) == len(questions)
    elif kind in ('command_approval', 'file_approval'):
        detail = params.get('command') or params.get('commandLine')
        if isinstance(detail, list):
            detail = json.dumps(detail, ensure_ascii=False) if all(isinstance(v, str) for v in detail) else None
        complete = isinstance(detail, str) and bool(detail.strip()) and len(detail) <= 6000
        if detail:
            result['details'] = (result['details'] + '\n' + text(detail)).strip()
        context = {k: v for k, v in params.items() if k not in ('threadId', 'conversationId', 'turnId', 'itemId',
                   'command', 'commandLine', 'reason', 'message', 'availableDecisions', 'changes') and v is not None}
        if context:
            result['details'] = (result['details'] + '\n' + json.dumps(context, ensure_ascii=False)).strip()
        if kind == 'file_approval':
            changes = params.get('changes')
            complete = isinstance(changes, dict) and bool(changes) and all(isinstance(path, str) and isinstance(change, dict) and isinstance(change.get('diff'), str) for path, change in changes.items())
            details = json.dumps(changes, ensure_ascii=False) if complete else ''
            complete = complete and len(details) <= 6000
            result['details'] = (result['details'] + '\n' + text(details)).strip()
        complete = complete and len(result['details']) <= 6000 and len(text(params.get('reason'), 100000)) <= 6000
        available = params.get('availableDecisions')
        allowed = {'accept', 'decline', 'cancel'} if available is None else {v for v in available if isinstance(v, str)} if isinstance(available, list) else set()
        if not complete:
            allowed.discard('accept')
            result['details'] = text(result['details'], 5500) + '\nDie vollständigen Angaben bitte in Codex prüfen.'
        result['choices'] = [dict(value=value, label=label) for value, label in
                             [('accept', 'Einmal erlauben'), ('decline', 'Ablehnen'), ('cancel', 'Abbrechen')] if value in allowed]
        result['can_respond'] = bool(result['choices'])
    elif kind == 'permissions':
        permissions = params.get('permissions')
        if isinstance(permissions, dict):
            full_details = (text(params.get('reason'), 100000) + '\n' + json.dumps(permissions, ensure_ascii=False)).strip()
            result['details'] = text(full_details)
            result['choices'] = ([dict(value='accept', label='Für diesen Durchlauf erlauben')] if len(full_details) <= 6000 else []) + [dict(value='decline', label='Ablehnen')]
            result['can_respond'] = True
    elif kind == 'mcp_elicitation':
        schema = params.get('requestedSchema')
        # General forms/URL authentication have distinct semantics: keep them in
        # Desktop until the exact schema is supported by the Cuntrol form.
        if params.get('mode') == 'form' and isinstance(schema, dict) and schema.get('type') == 'object' and not schema.get('properties') and not schema.get('required') and len(text(params.get('message'), 100000)) <= 6000:
            result['choices'] = [dict(value=v, label=l) for v, l in [('accept', 'Bestätigen'), ('decline', 'Ablehnen'), ('cancel', 'Abbrechen')]]
            result['can_respond'] = True
    return result


def response_parameters(request, answer, revision):
    normalized = normalize_request(request)
    if not normalized or revision != normalized['revision'] or not normalized['can_respond']:
        raise DeliveryError('Diese Rückfrage hat sich geändert oder kann nur in Codex beantwortet werden.')
    if not isinstance(answer, dict):
        raise DeliveryError('Die Antwort ist ungültig.')
    params, kind = request['params'], normalized['kind']
    if kind == 'user_input':
        answers = answer.get('answers')
        ids = {q['id'] for q in normalized['questions']}
        if not isinstance(answers, dict) or set(answers) != ids:
            raise DeliveryError('Bitte jede angezeigte Frage beantworten.')
        clean = {}
        for key, values in answers.items():
            if not isinstance(values, list) or not 1 <= len(values) <= 20 or any(not isinstance(v, str) or not v.strip() or len(v) > 8000 for v in values):
                raise DeliveryError('Die Antwort ist leer oder zu lang.')
            clean[key] = dict(answers=values)
        payload = dict(response=dict(answers=clean))
    else:
        decision = answer.get('decision')
        if decision not in {c['value'] for c in normalized['choices']}:
            raise DeliveryError('Diese Auswahl gehört nicht zur aktuellen Freigabe.')
        if kind in ('command_approval', 'file_approval'):
            payload = dict(decision=decision)
        elif kind == 'permissions':
            payload = dict(response=dict(permissions=params['permissions'] if decision == 'accept' else {}, scope='turn'))
        else:
            payload = dict(response=dict(action=decision, content={} if decision == 'accept' else None))
    return REQUEST_METHODS[request['method']][1], dict(requestId=request['id'], **payload)


def turns(state):
    history = state.get('turnHistory') or {}
    if isinstance(history, dict) and history.get('kind') == 'canonical':
        data = history.get('history') or {}
        entities = data.get('entitiesByKey') or {}
        return [entities[e['value']] for island in data.get('islands', []) if isinstance(island, dict)
                for e in island.get('entries', []) if isinstance(e, dict) and isinstance(entities.get(e.get('value')), dict)]
    return [t for t in state.get('turns', []) if isinstance(t, dict)]


def project_state(state, observed_at=None):
    observed_at = observed_at or time.time()
    recent = turns(state)[-20:]
    last = recent[-1] if recent else {}
    turn_id = last.get('turnId') if isinstance(last.get('turnId'), str) else None
    status = (state.get('threadRuntimeStatus') or {}).get('type', 'unknown')
    requests = [r for raw in state.get('requests', [])[:40] if (r := normalize_request(raw))]
    flags = (state.get('threadRuntimeStatus') or {}).get('activeFlags') or []
    if requests or flags:
        status = 'waiting_input' if any(r['kind'] == 'user_input' for r in requests) or 'waitingOnUserInput' in flags else 'waiting_approval' if requests or 'waitingOnApproval' in flags else status
    elif status != 'active' and last.get('status') in ('failed', 'interrupted'):
        status = last['status']
    if status not in ('active', 'idle', 'waiting_input', 'waiting_approval', 'failed', 'interrupted'):
        status = 'unknown'
    activity, plan, result, error = None, [], None, None
    items = [item for item in last.get('items', []) if isinstance(item, dict)]
    for item in items:
        kind = item.get('type')
        if kind == 'todo-list' and isinstance(item.get('plan'), list):
            plan = [dict(step=text(p.get('step'), 1000), status='in_progress' if p.get('status') == 'inProgress' else p.get('status')) for p in item['plan'][:40]
                    if isinstance(p, dict) and p.get('status') in ('pending', 'in_progress', 'inProgress', 'completed')]
        elif kind == 'agentMessage' and isinstance(item.get('text'), str):
            if item.get('phase') == 'final_answer' or last.get('status') == 'completed':
                content = text(item['text'], 16000)
                files = [dict(label=label[:150], path=path) for label, path in re.findall(r'\[([^\]]+)\]\((/[^)\n]+)\)', content)[:20]]
                result = dict(text=content, files=files, turn_id=turn_id)
            else:
                activity = dict(kind='commentary', text=text(item['text']), turn_id=turn_id)
        elif kind in ('commandExecution', 'mcpToolCall', 'fileChange') and item.get('status') in ('inProgress', 'running'):
            activity = dict(kind=kind, text={'commandExecution': 'Befehl läuft', 'mcpToolCall': 'Werkzeug arbeitet', 'fileChange': 'Dateien werden geändert'}[kind], turn_id=turn_id)
        elif kind == 'error':
            error = dict(message=text(item.get('message'), 2000), will_retry=bool(item.get('willRetry')), turn_id=turn_id)
    if isinstance(last.get('error'), dict):
        error = dict(message=text(last['error'].get('message'), 2000), will_retry=False, turn_id=turn_id)
    # Keep a previous completed answer while a later turn is active, but never
    # label the active commentary as a completed result.
    if result is None:
        for previous in reversed(recent[:-1]):
            if previous.get('status') == 'completed':
                messages = [i for i in previous.get('items', []) if isinstance(i, dict) and i.get('type') == 'agentMessage']
                if messages:
                    result = dict(text=text(messages[-1].get('text'), 16000), files=[],
                                  turn_id=previous.get('turnId') if isinstance(previous.get('turnId'), str) else None)
                    break
    if activity and result and activity['turn_id'] == result['turn_id'] and activity['text'].strip() == result['text'].strip():
        activity = None
    updated = state.get('updatedAt')
    updated = updated / 1000 if isinstance(updated, (int, float)) and updated > 1e11 else updated
    return dict(state=status, stale=state.get('resumeState') != 'resumed', observed_at=observed_at,
                last_activity_at=updated if isinstance(updated, (int, float)) else None,
                turn_id=turn_id, turn_status=last.get('status'), activity=activity, plan=plan, plan_turn_id=turn_id if plan else None,
                requests=requests, result=result, error=error, usage=numeric_usage(state.get('latestTokenUsageInfo')))


def scope_runtime(runtime, bound_turn_ids):
    """Expose card content only for exact, externally confirmed turn bindings.

    Shared-owner state remains neutral. Pending questions without a card binding
    remain available separately as owner_requests, never as the card's questions.
    This function neither infers associations nor changes the observer's cache.
    """
    scoped = copy.deepcopy(runtime) if isinstance(runtime, dict) else {}
    bound = {value for value in bound_turn_ids if isinstance(value, str) and value} if isinstance(bound_turn_ids, (list, tuple, set, frozenset)) else set()

    def matches(value):
        return isinstance(value, str) and bool(value) and value in bound

    matched_content = False
    for key in ('activity', 'result', 'error'):
        content = scoped.get(key)
        if isinstance(content, dict) and matches(content.get('turn_id')):
            matched_content = True
        elif key in scoped:
            scoped[key] = None
    if scoped.get('plan') and matches(scoped.get('plan_turn_id')):
        matched_content = True
    else:
        if 'plan' in scoped:
            scoped['plan'] = []
        if 'plan_turn_id' in scoped:
            scoped['plan_turn_id'] = None
    if 'requests' in scoped or 'owner_requests' in scoped:
        requests = [request for key in ('requests', 'owner_requests') for request in (scoped.get(key) or []) if isinstance(request, dict)]
        scoped['requests'] = [request for request in requests if matches(request.get('turn_id'))]
        scoped['owner_requests'] = [request for request in requests if not matches(request.get('turn_id'))]
        matched_content = matched_content or bool(scoped['requests'])
    activity, result = scoped.get('activity'), scoped.get('result')
    if activity and result and text(activity.get('text'), 16000).strip() == text(result.get('text'), 16000).strip():
        scoped['activity'] = None
    scoped['content_scope'] = 'card' if matched_content else 'owner'
    scoped['active_for_card'] = bool(matches(scoped.get('turn_id')) and not scoped.get('stale')
                                   and scoped.get('state') in ('active', 'waiting_input', 'waiting_approval'))
    return scoped


def numeric_usage(value, depth=0):
    if depth > 4:
        return None
    if type(value) in (int, float):
        return value
    if isinstance(value, dict):
        return {k: clean for k, v in list(value.items())[:30] if (clean := numeric_usage(v, depth + 1)) is not None}
    return None


def compact_state(state):
    def compact(value, key='', depth=0):
        if depth > 25:
            return None
        if isinstance(value, str):
            return '' if value.startswith('data:') or key in ('aggregatedOutput', 'rawOutput', 'arguments', 'summary', 'content') else value[:16000]
        if isinstance(value, list):
            if len(value) > 65536:
                raise ValueError('Runtime array too large')
            return [compact(v, '', depth + 1) if key != 'items' or i >= len(value) - 120 else None for i, v in enumerate(value)]
        if isinstance(value, dict):
            if len(value) > 65536:
                raise ValueError('Runtime object too large')
            if str(value.get('type', '')).lower().startswith('reasoning'):
                # Preserve its array slot, but ignore both existing reasoning
                # and later nested patches into the deliberately discarded item.
                return None
            return {k: compact(v, k, depth + 1) for k, v in value.items()}
        return value
    selected = {k: v for k, v in state.items() if k in ROOT_KEYS}
    history = selected.get('turnHistory')
    if isinstance(history, dict) and history.get('kind') == 'canonical':
        data = history.get('history') or {}
        keep = {e.get('value') for island in data.get('islands', []) for e in island.get('entries', [])[-20:] if isinstance(e, dict)}
        selected['turnHistory'] = {**history, 'history': {**data, 'entitiesByKey': {k: v if k in keep else None for k, v in data.get('entitiesByKey', {}).items()}}}
    clean = compact(selected)
    size = len(json.dumps(clean, ensure_ascii=False).encode())
    if size > 4 * 1024 * 1024:
        raise ValueError('Runtime owner cache too large')
    return clean, size


def apply_patches(state, patches):
    if not isinstance(patches, list) or len(patches) > 10000:
        raise ValueError('Invalid patches')
    for patch in patches:
        if not isinstance(patch, dict) or patch.get('op') not in ('add', 'remove', 'replace') or not isinstance(patch.get('path'), list):
            raise ValueError('Invalid patch')
        path = patch['path']
        if not path or len(path) > 30 or any(type(k) not in (str, int) for k in path):
            raise ValueError('Invalid patch path')
        if path[0] not in ROOT_KEYS:
            continue
        parent = state
        for key in path[:-1]:
            if parent is None:
                break  # deliberately discarded old item/turn
            if isinstance(parent, dict):
                if key not in parent:
                    raise ValueError('Patch parent is missing')
                parent = parent[key]
            elif isinstance(parent, list) and type(key) is int and 0 <= key < len(parent):
                parent = parent[key]
            else:
                raise ValueError('Invalid patch parent')
        if parent is None:
            continue
        key, op = path[-1], patch['op']
        if isinstance(parent, list):
            if key == 'length' and op == 'replace' and type(patch.get('value')) is int and 0 <= patch['value'] <= len(parent):
                del parent[patch['value']:]
                continue
            if type(key) is not int or key < 0 or key > len(parent) or (op != 'add' and key == len(parent)):
                raise ValueError('Invalid array patch')
            if op == 'add': parent.insert(key, patch.get('value'))
            elif op == 'remove': parent.pop(key)
            else: parent[key] = patch.get('value')
        elif isinstance(parent, dict):
            if op != 'add' and key not in parent:
                raise ValueError('Patch target is missing')
            if op == 'remove': del parent[key]
            else: parent[key] = patch.get('value')
        else:
            raise ValueError('Invalid patch target')
    return state


class RuntimeObserver:
    def __init__(self, desktop, on_change=None, max_owners=MAX_OWNERS, autostart=True):
        self.desktop, self.on_change = desktop, on_change or (lambda: None)
        self.max_owners = min(MAX_OWNERS, max_owners)
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._wanted, self._private = set(), set()
        self._views, self._streams = {}, {}
        self._socket, self._thread = None, None
        self._autostart = autostart
        self._pending_change = False
        self._last_notified = None

    def set_cards(self, cards):
        wanted = {c.get('thread_id') for c in cards if c.get('thread_id') in (self.desktop.allowed if self.desktop else set())
                  and c.get('host_id', 'local') == 'local' and c.get('owner_state') not in ('archived', 'removed') and not c.get('archived')}
        with self._lock:
            self._wanted = set(sorted(wanted)[:self.max_owners])
            self._private = {c.get('thread_id') for c in cards if c.get('visibility') == 'private'}
            for thread in set(self._views) - self._wanted:
                self._views.pop(thread, None)
            if self._autostart and self.desktop and self._wanted and self._thread is None:
                self._thread = threading.Thread(target=self._run, name='cuntrol-runtime', daemon=True)
                self._thread.start()

    def snapshot(self, thread_id):
        with self._lock:
            value = self._views.get(thread_id)
            return copy.deepcopy(value) if value else dict(state='unknown', stale=True, observed_at=None, requests=[], plan=[])

    def project(self, cards):
        result = []
        for card in cards:
            runtime = self.snapshot(card.get('thread_id'))
            with self._lock:
                private_owner = card.get('thread_id') in self._private
            if private_owner and card.get('visibility') != 'private':
                runtime = {k: v for k, v in runtime.items() if k in ('state', 'stale', 'observed_at', 'last_activity_at')}
                runtime['private_details'] = True
            result.append({**card, 'codex': runtime})
        return result

    def _publish(self, thread, value):
        with self._lock:
            if thread not in self._wanted:
                return
            old = self._views.get(thread)
            # Observation timestamps alone are not meaningful UI updates.
            changed = {k: v for k, v in (old or {}).items() if k != 'observed_at'} != {k: v for k, v in value.items() if k != 'observed_at'}
            self._views[thread] = value
            if changed:
                self._pending_change = True
        self._flush()

    def _flush(self):
        with self._lock:
            now = time.monotonic()
            if not self._pending_change or self._last_notified is not None and now - self._last_notified < 1:
                return
            self._pending_change = False
            self._last_notified = now
        self.on_change()

    def _stale(self, thread):
        value = self.snapshot(thread)
        value['stale'] = True
        self._publish(thread, value)

    def _unavailable(self, reason):
        # Nothing listens on the Desktop socket. That is a known fact, not an
        # unknown runtime: say so on every observed card. The value carries no
        # timestamp, so the retry loop does not produce UI updates.
        with self._lock:
            wanted = sorted(self._wanted)
        for thread in wanted:
            self._publish(thread, dict(state='unavailable', stale=True, observed_at=None,
                                       requests=[], plan=[], reason=reason))

    def _connected(self):
        with self._lock:
            for thread in [t for t, view in self._views.items() if view.get('state') == 'unavailable']:
                self._views.pop(thread)
                self._pending_change = True

    def _subscribe(self, socket_, client, thread, owner, following):
        self.desktop.write(socket_, dict(type='broadcast', method='thread-stream-following-changed', version=1,
            sourceClientId=client, targetClientIds=[owner], params=dict(hostId='local', conversationId=thread, following=following)))

    def _event(self, event):
        if event.get('type') == 'broadcast' and event.get('method') == 'client-status-changed':
            params = event.get('params') or {}
            if isinstance(params, dict) and params.get('status') == 'disconnected':
                for thread, stream in list(self._streams.items()):
                    if stream['owner'] == params.get('clientId'):
                        self._stale(thread)
                        self._streams.pop(thread)
            return
        if event.get('type') == 'broadcast' and event.get('method') == 'thread-archived':
            params = event.get('params') or {}
            if isinstance(params, dict):
                thread = params.get('conversationId') or params.get('threadId')
                stream = self._streams.get(thread)
                if stream and params.get('hostId') == 'local' and event.get('sourceClientId') == stream['owner']:
                    self._stale(thread)
                    self._streams.pop(thread)
            return
        if event.get('type') != 'broadcast' or event.get('method') != 'thread-stream-state-changed' or event.get('version') != 11:
            return
        params = event.get('params') or {}
        thread = params.get('conversationId')
        stream = self._streams.get(thread)
        if not stream or params.get('hostId') != 'local' or event.get('sourceClientId') != stream['owner']:
            return
        change = params.get('change') or {}
        revision = change.get('revision')
        if type(revision) is not int or revision < 0:
            raise ValueError('Invalid stream revision')
        if change.get('type') == 'snapshot':
            state = change.get('conversationState')
            if not isinstance(state, dict) or state.get('id') != thread or state.get('hostId') != 'local':
                raise ValueError('Invalid runtime snapshot')
        elif change.get('type') == 'patches':
            if stream.get('revision') != change.get('baseRevision') or revision <= change['baseRevision'] or 'state' not in stream:
                raise ValueError('Runtime revision gap')
            state = apply_patches(stream['state'], change.get('patches'))
        else:
            return
        state, size = compact_state(state)
        if size + sum(s.get('size', 0) for key, s in self._streams.items() if key != thread) > MAX_CACHE_BYTES:
            raise ValueError('Runtime cache budget exceeded')
        stream.update(state=state, size=size, revision=revision, ready=True)
        self._publish(thread, project_state(state))

    def _request(self, socket_, client, method, params):
        request_id = str(uuid.uuid4())
        self.desktop.write(socket_, dict(type='request', requestId=request_id, sourceClientId=client,
            version=0 if method == 'initialize' else 1, method=method, params=params, timeoutMs=2000))
        deadline = time.monotonic() + 3
        while True:
            event = self.desktop.read(socket_, deadline)
            if event.get('requestId') == request_id:
                return event
            self._event(event)

    def _run(self):
        backoff = 1
        while not self._closed.is_set():
            try:
                with self.desktop.connect() as socket_:
                    self._socket = socket_
                    init = self._request(socket_, 'initializing-client', 'initialize', {'clientType': 'cuntrol-observer'})
                    client = init.get('result', {}).get('clientId')
                    if not isinstance(client, str):
                        raise ValueError('Runtime initialization failed')
                    self._connected()
                    self._streams = {}
                    retry = {}
                    while not self._closed.is_set():
                        self._flush()
                        with self._lock:
                            wanted = set(self._wanted)
                        for thread in set(self._streams) - wanted:
                            self._subscribe(socket_, client, thread, self._streams[thread]['owner'], False)
                            self._streams.pop(thread)
                        for thread in sorted(wanted - set(self._streams)):
                            if time.monotonic() < retry.get(thread, 0):
                                continue
                            owner = self._request(socket_, client, 'thread-owner-discovery', dict(hostId='local', conversationId=thread))
                            if owner.get('resultType') != 'success' or not isinstance(owner.get('handledByClientId'), str):
                                retry[thread] = time.monotonic() + 30
                                self._stale(thread)
                                continue
                            self._streams[thread] = dict(owner=owner['handledByClientId'], deadline=time.monotonic() + 15, checked_at=time.monotonic())
                            self._subscribe(socket_, client, thread, owner['handledByClientId'], True)
                            break  # receive the initial snapshot before discovering another owner
                        for thread, stream in list(self._streams.items()):
                            if not stream.get('ready') and time.monotonic() > stream['deadline']:
                                raise TimeoutError('Runtime snapshot unavailable')
                            if stream.get('ready') and time.monotonic() - stream.get('checked_at', 0) >= 10:
                                owner = self._request(socket_, client, 'thread-owner-discovery', dict(hostId='local', conversationId=thread))
                                stream['checked_at'] = time.monotonic()
                                if owner.get('resultType') != 'success' or owner.get('handledByClientId') != stream['owner']:
                                    self._stale(thread)
                                    self._streams.pop(thread, None)
                                break
                        # No short socket deadline mid-frame: select the next frame,
                        # then bound its complete read separately.
                        import select
                        if select.select([socket_], [], [], 1)[0]:
                            self._event(self.desktop.read(socket_, time.monotonic() + 18))
                            backoff = 1
            except TransportUnavailable as exc:
                self._unavailable(str(exc))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, DeliveryError):
                for thread in list(self._streams):
                    self._stale(thread)
            finally:
                self._socket = None
                self._streams = {}
            if self._closed.wait(backoff):
                break
            backoff = min(30, backoff * 2)

    def close(self):
        self._closed.set()
        socket_ = self._socket
        if socket_:
            try: socket_.shutdown(socket.SHUT_RDWR)
            except OSError: pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
