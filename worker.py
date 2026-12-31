"""Direct HTTPS only. Each provider receives only its own credential."""
from datetime import timezone, timedelta
from http.client import HTTPSConnection
import json
import os
import re
import time

import content
from content import require

JST = timezone(timedelta(hours=9))
VENDORS = ('openai', 'anthropic', 'gemini')


def mode():
    return os.environ.get('COUNCIL_MODE', 'demo')


def policy():
    if mode() == 'demo':
        return
    require(mode() == 'live', 'AUTH_REQUIRED')
    for vendor in VENDORS:
        key = os.environ.get(vendor.upper() + '_API_KEY', '')
        model = os.environ.get(vendor.upper() + '_MODEL', '')
        require(re.fullmatch(r'[!-~]{1,512}', key) and
                re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}', model), 'AUTH_REQUIRED')


def parse(text):
    def unique(items):
        require(len(dict(items)) == len(items), 'INVALID_OUTPUT')
        return dict(items)

    def reject(_):
        raise ValueError('INVALID_OUTPUT')

    value = json.loads(text, object_pairs_hook=unique, parse_constant=reject)
    require(type(value) is dict, 'INVALID_OUTPUT')
    return value


def request(vendor, prompt, timeout):
    key = os.environ[vendor.upper() + '_API_KEY']
    model = os.environ[vendor.upper() + '_MODEL']
    headers = {'Content-Type': 'application/json'}
    if vendor == 'openai':
        host, path = 'api.openai.com', '/v1/responses'
        headers['Authorization'] = 'Bearer ' + key
        body = dict(model=model, input=prompt, store=False, max_output_tokens=2048,
                    text={'format': {'type': 'json_object'}})
    elif vendor == 'anthropic':
        host, path = 'api.anthropic.com', '/v1/messages'
        headers.update({'x-api-key': key, 'anthropic-version': '2023-06-01'})
        body = dict(model=model, messages=[dict(role='user', content=prompt)], max_tokens=2048)
    elif vendor == 'gemini':
        host = 'generativelanguage.googleapis.com'
        path = '/v1beta/models/' + model + ':generateContent'
        headers['x-goog-api-key'] = key
        body = dict(contents=[dict(parts=[dict(text=prompt)])],
                    generationConfig=dict(responseMimeType='application/json', maxOutputTokens=2048))
    else:
        raise ValueError('INVALID_INPUT')

    conn = HTTPSConnection(host, timeout=timeout)
    try:
        conn.request('POST', path, content.encode(body).encode(), headers)
        response = conn.getresponse()
        require(response.status == 200, 'PROVIDER_ERROR')
        data = response.read(1048577)
        require(len(data) <= 1048576, 'INVALID_OUTPUT')
        obj = parse(data.decode())
        if vendor == 'openai':
            require(obj['status'] == 'completed', 'INVALID_OUTPUT')
            parts = [p['text'] for m in obj['output'] if m['type'] == 'message'
                     for p in m['content'] if p['type'] == 'output_text']
        elif vendor == 'anthropic':
            require(obj['stop_reason'] == 'end_turn', 'INVALID_OUTPUT')
            parts = [p['text'] for p in obj['content'] if p['type'] == 'text']
        else:
            rows = obj['candidates']
            require(len(rows) == 1 and rows[0]['finishReason'] == 'STOP', 'INVALID_OUTPUT')
            parts = [p['text'] for p in rows[0]['content']['parts'] if not p.get('thought')]
        require(len(parts) == 1, 'INVALID_OUTPUT')
        return parts[0]
    except (OSError, KeyError, TypeError, IndexError) as exc:
        raise ValueError('PROVIDER_ERROR') from exc
    finally:
        conn.close()


def run(job, text, db, cancelled, release):
    lines = content.source(text)
    answers, reviews = {}, {}
    for i, vendor in enumerate(VENDORS * 2):
        policy()
        if i < 3:
            prompt, aliases = content.initial(lines), {}
        else:
            prompt, aliases = content.critique(lines, answers, vendor)
        require(not cancelled(), 'CANCELLED')
        remaining = db.reserve(job, i, vendor, {'mode': mode()})
        start = time.monotonic()
        if mode() == 'demo':
            raw = content.encode({a: '不明' for a in aliases} if aliases else
                                 dict(answer='模擬回答', evidence=[lines[0]['line']]))
        else:
            require(remaining > 0 and not cancelled(), 'CANCELLED')
            raw = request(vendor, prompt, min(remaining, 110))
        parsed = content.answer(raw, lines, aliases)
        (reviews if aliases else answers)[vendor] = parsed
        db.accept(job, i, int((time.monotonic() - start) * 1000), 1, 0)
    return dict(reviewed_targets=sum(map(len, reviews.values())), mode=mode(),
                answers=answers, reviews=reviews)
