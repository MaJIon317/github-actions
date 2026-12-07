"""Telegram transport. No credentials or response descriptions are logged."""
import json
import time
import urllib.error
import urllib.request

def send(token, body, method='sendMessage'):
    """Return the API result, or None. Never print exceptions/response descriptions."""
    if method not in ('sendMessage', 'editMessageText'):
        raise ValueError('Unsupported Telegram method')
    for attempt in range(3):
        request = urllib.request.Request('https://api.telegram.org/bot' + token + '/' + method,
                                         data=json.dumps(body).encode(),
                                         headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                result = json.load(response)
            if result.get('ok'):
                return result.get('result')
            code = result.get('error_code', 0)
        except urllib.error.HTTPError as error:
            code = error.code
            try:
                result = json.loads(error.read())
            except (ValueError, OSError):
                result = {}
        except (urllib.error.URLError, OSError, ValueError):
            code, result = 0, {}
        if (method == 'editMessageText' and code == 400 and
                'message is not modified' in result.get('description', '').lower()):
            return True
        if code and code != 429 and code < 500:
            break
        delay = result.get('parameters', {}).get('retry_after', 2 ** attempt)
        if attempt == 2 or not isinstance(delay, (int, float)) or delay > 15:
            break
        time.sleep(max(1, delay))
    return None
