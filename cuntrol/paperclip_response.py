"""Explicit owner selections mapped to a freshly verified native interaction.

Never derive an approval from human prose. No remembered permissions, generic
API proxy, or automatic retry after a native POST with an uncertain result.
"""
from .paperclip_reply import COMPANY, ReplyError


def _invalid():
    raise ReplyError("Die Paperclip-Auswahl passt nicht zur angezeigten Frage. Bitte neu öffnen.")


def _text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        _invalid()
    return value.strip()


def validate_response(card, response, text):
    """Bind the durable selection to the exact human-readable local receipt."""
    if not isinstance(response, dict):
        _invalid()
    confirmation = card.get('paperclip_confirmation')
    if confirmation:
        if set(response) != {'decision', 'reason'} or response['decision'] not in ('accept', 'reject'):
            _invalid()
        reason = _text(response['reason'], 3000)
        decision = response['decision']
        if decision == 'accept' and reason:
            _invalid()
        if decision == 'reject' and confirmation['reject_requires_reason'] and not reason:
            _invalid()
        expected = confirmation['prompt'] + '\nAntwort: ' + confirmation[decision]
        if decision == 'reject' and reason:
            expected += '\nBegründung / Alternative: ' + reason
        result = {'decision': decision, 'reason': reason}
    else:
        questions = card.get('paperclip_questions')
        answers = response.get('answers')
        if (not questions or set(response) != {'answers'} or not isinstance(answers, list)
                or len(answers) != len(questions)):
            _invalid()
        lines, normalized = [], []
        for question, answer in zip(questions, answers):
            if not isinstance(answer, dict) or set(answer) != {'selections', 'other'}:
                _invalid()
            selections, other = answer['selections'], _text(answer['other'], 2000)
            if not isinstance(selections, list) or len(selections) > len(question['options']):
                _invalid()
            if other and not question['allow_other']:
                _invalid()
            if question['selection_mode'] == 'single' and len(selections) > 1:
                _invalid()
            picked, selected, indices = [], [], []
            for selection in selections:
                if not isinstance(selection, dict) or set(selection) != {'option', 'text'}:
                    _invalid()
                index, extra = selection['option'], _text(selection['text'], 2000)
                if type(index) is not int or not 0 <= index < len(question['options']) or index in indices:
                    _invalid()
                option = question['options'][index]
                if bool(extra) != bool(option['free_text']):
                    _invalid()
                indices.append(index)
                selected.append({'option': index, 'text': extra})
                picked.append(option['label'] + (': ' + extra if extra else ''))
            if indices != sorted(indices):
                _invalid()
            if other:
                picked.append(other)
            if question['required'] and not picked:
                _invalid()
            if picked:
                lines.append(question['prompt'] + '\nAntwort: ' + '; '.join(picked))
            normalized.append({'selections': selected, 'other': other})
        expected = '\n\n'.join(lines)
        result = {'answers': normalized}
    if not expected or text != expected:
        _invalid()
    return result


def prepare_response(card, current, text, response):
    response = validate_response(card, response, text)
    payload = current.get('payload')
    if not isinstance(payload, dict):
        _invalid()
    # Rich tool/credential approvals require their native preview and controls.
    if payload.get('toolAction') or payload.get('secretProposal'):
        raise ReplyError("Diese Freigabe benötigt den Originaldialog in Paperclip.")
    if 'decision' in response:
        if current['kind'] != 'request_confirmation':
            _invalid()
        projected = card['paperclip_confirmation']
        for local, native in (('prompt', 'prompt'), ('accept', 'acceptLabel'), ('reject', 'rejectLabel')):
            if projected[local] != _text(payload.get(native), 4000 if local == 'prompt' else 500):
                _invalid()
        if projected['reject_requires_reason'] != bool(payload.get('rejectRequiresReason')):
            _invalid()
        details = payload.get('detailsMarkdown') or ''
        if _text(details, 12000) != (card.get('details') or ''):
            _invalid()
        action = response['decision']
        body = {'reason': response['reason']} if action == 'reject' else {}
        status = 'accepted' if action == 'accept' else 'rejected'
    else:
        if current['kind'] != 'ask_user_questions':
            _invalid()
        native_questions = payload.get('questions')
        questions = card['paperclip_questions']
        if not isinstance(native_questions, list) or len(native_questions) != len(questions):
            _invalid()
        answers, question_ids = [], set()
        for question, native, answer in zip(questions, native_questions, response['answers']):
            if not isinstance(native, dict) or not isinstance(native.get('options'), list):
                _invalid()
            options = native['options']
            if (question['prompt'] != _text(native.get('prompt'), 2000)
                    or question['help_text'] != _text(native.get('helpText') or '', 1200)
                    or question['required'] != bool(native.get('required'))
                    or question['allow_other'] != bool(native.get('allowOther'))
                    or question['selection_mode'] != native.get('selectionMode', 'single')
                    or len(options) != len(question['options'])):
                _invalid()
            qid = _text(native.get('id'), 160)
            if not qid or qid in question_ids:
                _invalid()
            question_ids.add(qid)
            option_ids = set()
            for option, local in zip(options, question['options']):
                if (not isinstance(option, dict) or local['label'] != _text(option.get('label'), 300)
                        or local['free_text'] != bool(option.get('freeText'))):
                    _invalid()
                oid = _text(option.get('id'), 160)
                if not oid or oid in option_ids:
                    _invalid()
                option_ids.add(oid)
            extra = [question['options'][s['option']]['label'] + ': ' + s['text']
                     for s in answer['selections'] if s['text']]
            if answer['other']:
                extra.append(answer['other'])
            answers.append({'questionId': qid,
                            'optionIds': [options[s['option']]['id'] for s in answer['selections']],
                            'otherText': '\n'.join(extra) or None})
        action, status, body = 'respond', 'answered', {'answers': answers}
    return action, status, body


def deliver_response(card, current, text, response, request, board_user_id="local-board"):
    action, status, body = prepare_response(card, current, text, response)
    path = f"/issues/{current['issueId']}/interactions"
    # No native request-id parameter exists. The local sending journal is the
    # dispatch guard. A lost POST response stays unknown and is never replayed.
    posted = request('POST', f"{path}/{current['id']}/{action}", body)
    try:
        observed = request('GET', path)
        observed = next((i for i in observed if i.get('id') == current['id']), None)
        for value in (posted, observed):
            if (not isinstance(value, dict) or value.get('id') != current['id']
                    or value.get('issueId') != current['issueId'] or value.get('companyId') != COMPANY
                    or value.get('status') != status or value.get('resolvedByUserId') != board_user_id
                    or value.get('resolvedByAgentId') or not value.get('resolvedAt')):
                raise ReplyError("Paperclip hat die native Antwort noch nicht eindeutig bestätigt.", True)
        if any(posted.get(k) != observed.get(k) for k in ('result', 'resolvedAt', 'kind')):
            raise ReplyError("Paperclip-Antwort und Readback stimmen nicht überein.", True)
        if action in ('accept', 'reject') and (posted.get('result', {}).get('outcome') != status
                or (action == 'reject' and (posted.get('result', {}).get('reason') or '') != body['reason'])):
            raise ReplyError("Paperclip hat eine andere Entscheidung bestätigt.", True)
        if action == 'respond' and posted.get('result', {}).get('answers') != body['answers']:
            # Paperclip omits empty optional otherText values when normalizing.
            wanted = [{k: v for k, v in a.items() if v is not None} for a in body['answers']]
            if posted.get('result', {}).get('answers') != wanted:
                raise ReplyError("Paperclip hat andere Antworten bestätigt.", True)
    except ReplyError as exc:
        raise ReplyError(str(exc), True) from None
    except (TypeError, AttributeError):
        raise ReplyError("Paperclip-Antwortreadback fehlt.", True) from None
    return 'Paperclip-Entscheidung bestätigt: ' + current['id']
