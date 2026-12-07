"""Recipient grouping by chat and topic, using opaque keys in state."""
import hashlib
import json

def recipients(targets, envs):
    """Group all environments for a recipient; topics remain independent."""
    found = {}
    for env in envs:
        entries = targets.get(env, [])
        if not isinstance(entries, list):
            raise ValueError('Environment targets must be arrays')
        for entry in entries:
            chat = entry['chat_id']
            thread = entry.get('message_thread_id')
            if not isinstance(chat, (str, int)) or isinstance(chat, bool) or not str(chat):
                raise ValueError('Invalid chat_id')
            if thread is not None and (type(thread) is not int or thread <= 0):
                raise ValueError('Invalid message_thread_id')
            identity = json.dumps([str(chat), thread], separators=(',', ':'))
            key = hashlib.sha256(identity.encode()).hexdigest()
            if key not in found:
                found[key] = {'key': key, 'target': {'chat_id': chat, **(
                    {'message_thread_id': thread} if thread is not None else {})}, 'envs': []}
            if env not in found[key]['envs']:
                found[key]['envs'].append(env)
    return list(found.values())
