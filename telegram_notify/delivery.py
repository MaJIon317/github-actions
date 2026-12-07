"""One initial message, edits thereafter, and one separate final error alert."""
from .telegram import send


def dispatch(token, targets, view, phase, ids, client=send, checkpoint=None, alerted=None):
    failed = False
    alerted = alerted if alerted is not None else []
    checkpoint = checkpoint or (lambda: None)
    checkpoint()
    for index, receiver in enumerate(targets, 1):
        key, target = receiver['key'], receiver['target']
        body, alert = view(receiver['envs'])
        message_id = ids.get(key)
        updated = False
        if phase != 'start' and message_id:
            updated = client(token, {**body, 'chat_id': target['chat_id'], 'message_id': message_id},
                             'editMessageText') is not None
        if phase == 'start':
            sent = client(token, {**body, **target})
            message_id = sent.get('message_id') if isinstance(sent, dict) else None
            updated = type(message_id) is int and message_id > 0
            if updated:
                ids[key] = message_id
                checkpoint()
        if not updated and (phase in ('start', 'result') or ids.get(key)):
            print(f'::warning::Telegram notification failed for recipient #{index}.')
            failed = True
        if phase == 'result' and alert and key not in alerted:
            if client(token, {**alert, **target}) is None:
                print(f'::warning::Telegram error alert failed for recipient #{index}.')
                failed = True
            else:
                alerted.append(key)
                checkpoint()
    return int(failed)
