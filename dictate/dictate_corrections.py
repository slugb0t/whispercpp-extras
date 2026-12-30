# SPDX-License-Identifier: MIT
"""Local, versioned conversation corrections. No inference or original-file writes."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import time
import uuid

from dictate_speakers import audio_signature, stamp, transcript_digest

CORRECTIONS = '.corrections.json'
LIMIT = 8 * 1024 * 1024
HISTORY = 30


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def bounded_number(value, maximum):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum + .1


def name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80 or any(ord(c) < 32 for c in value):
        raise ValueError('Enter a speaker name of 1 to 80 characters.')
    return value.strip()


def base_state(lines, duration):
    rows, registry = [], {}
    for index, original in enumerate(lines):
        row = copy.deepcopy(original)
        start = min(max(0, float(row['start'])), max(0, duration - .001))
        following = next((r['start'] for r in lines[index + 1:] if r['start'] > start), duration)
        end = row.get('end', following) if 'begin' not in row else following
        end = min(duration, max(start + .001, float(end)))
        source = row.get('source') or ('microphone' if row.get('who') == 'You' else 'computer' if row.get('who') == 'Others' else 'audio')
        key = 'microphone' if source == 'microphone' else 'computer:' + str(row.get('speaker') or 'unknown') if source == 'computer' else 'audio'
        registry.setdefault(key, {'label': row.get('who') or 'Audio', 'source': source, 'index': int(row.get('speaker_index', 0))})
        row.update(start=start, end=end, source=source, speaker_key=key,
                   line_id=digest([index, start, end, source, row.get('speaker'), row['text']])[:32],
                   overlap=bool(row.get('overlap')), corrected=False)
        rows.append(row)
    if any(row['source'] == 'computer' for row in rows):
        registry.setdefault('computer:unknown', {'label': 'Computer audio', 'source': 'computer', 'index': 0})
    return {'lines': rows, 'speakers': registry}


def validate_state(state, duration):
    if not isinstance(state, dict) or not isinstance(state.get('lines'), list) or len(state['lines']) > 50000:
        raise ValueError('Saved corrections are unreadable.')
    registry = state.get('speakers')
    if not isinstance(registry, dict) or not 1 <= len(registry) <= 24:
        raise ValueError('Saved speaker names are unreadable.')
    for key, speaker in registry.items():
        if not isinstance(key, str) or len(key) > 120 or not isinstance(speaker, dict):
            raise ValueError('Invalid saved speaker.')
        name(speaker['label'])
        if speaker['source'] not in ('microphone', 'computer', 'audio') or type(speaker['index']) is not int or not 0 <= speaker['index'] <= 20:
            raise ValueError('Invalid saved speaker.')
    seen = set()
    for row in state['lines']:
        if (not isinstance(row, dict) or not re.fullmatch('[a-f0-9]{32}', row.get('line_id', ''))
                or row['line_id'] in seen or row.get('speaker_key') not in registry
                or not bounded_number(row.get('start'), duration) or not bounded_number(row.get('end'), duration)
                or row['end'] <= row['start'] or not isinstance(row.get('text'), str) or len(row['text']) > 50000
                or row.get('source') != registry[row['speaker_key']]['source'] or type(row.get('overlap')) is not bool):
            raise ValueError('Invalid saved correction block.')
        seen.add(row['line_id'])


def read_document(path, folder, pieces, original_text, lines, duration):
    state = base_state(lines, duration)
    signature = audio_signature(folder, pieces)
    baseline = digest([transcript_digest(original_text), state])
    fresh = {'schema': 1, 'audio': signature, 'baseline': baseline, 'duration': duration,
             'state': state, 'history': [], 'future': [], 'updated_at': 0}
    if not path.exists():
        return fresh, None, False
    try:
        if path.stat().st_size > LIMIT:
            raise ValueError('Corrections exceed the size limit.')
        document = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(document, dict) or document.get('schema') != 1:
            raise ValueError('Unsupported correction file.')
        expected = {entry['name']: entry for entry in document['audio']}
        if any(expected.get(entry['name']) != entry for entry in signature):
            return fresh, 'The audio changed. Saved corrections were preserved separately.', False
        stored_duration = document['duration']
        if not bounded_number(stored_duration, 10000000) or stored_duration <= 0:
            raise ValueError('Invalid correction duration.')
        validate_state(document['state'], stored_duration)
        for key in ('history', 'future'):
            if not isinstance(document[key], list) or len(document[key]) > HISTORY:
                raise ValueError('Invalid correction history.')
            for snapshot in document[key]:
                validate_state(snapshot, stored_duration)
        return document, None, document['baseline'] != baseline
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return fresh, 'Saved corrections are unreadable. The unedited conversation is shown.', False


def view(path, folder, pieces, original_text, lines, duration):
    document, error, source_changed = read_document(path, folder, pieces, original_text, lines, duration)
    result = copy.deepcopy(document['state']['lines'])
    options = [{'key': key, **speaker} for key, speaker in document['state']['speakers'].items()]
    for row in result:
        speaker = document['state']['speakers'][row['speaker_key']]
        row.update(who=speaker['label'], speaker_index=speaker['index'], time=stamp(row['start']))
    result.sort(key=lambda row: row['start'])
    metadata = {'revision': digest(document), 'can_edit': bool(result) and duration > 0 and not error,
                'saved': path.exists() and not error, 'undo': len(document['history']),
                'redo': len(document['future']), 'source_changed': source_changed, 'error': error}
    return result, metadata, options


def update(path, folder, pieces, original_text, lines, duration, data, atomic_json):
    document, error, _ = read_document(path, folder, pieces, original_text, lines, duration)
    if error:
        raise ValueError(error)
    if not document['state']['lines']:
        raise ValueError('There are no timed transcript blocks to correct.')
    if data.get('revision') != digest(document):
        raise ValueError('The conversation changed. Reopen the block before saving.')
    operation = data.get('operation')
    current = copy.deepcopy(document['state'])
    if operation in ('undo', 'redo'):
        source, destination = ('history', 'future') if operation == 'undo' else ('future', 'history')
        if not document[source]:
            raise ValueError('There is nothing to ' + operation + '.')
        document[destination].append(current)
        document['state'] = document[source].pop()
    else:
        registry = current['speakers']
        if operation == 'rename':
            key = data.get('speaker_key')
            if key not in registry:
                raise ValueError('Choose a speaker in this recording.')
            registry[key]['label'] = name(data.get('name'))
        elif operation == 'latest':
            current = base_state(lines, duration)
            document['baseline'] = digest([transcript_digest(original_text), current])
        elif operation in ('edit', 'split', 'merge'):
            index = next((i for i, row in enumerate(current['lines']) if row['line_id'] == data.get('line_id')), None)
            if index is None:
                raise ValueError('This transcript block changed. Reopen it.')
            row = current['lines'][index]
            patch = data.get('patch', {})
            if not isinstance(patch, dict):
                raise ValueError('Invalid block correction.')
            if patch.get('speaker_key') == '__new__':
                if len(registry) >= 24 or row['source'] != 'computer':
                    raise ValueError('A new computer speaker cannot be added here.')
                slot = max((s['index'] for s in registry.values()), default=0) + 1
                if slot > 20:
                    raise ValueError('This recording already has 20 computer speakers.')
                key = 'computer:manual-' + uuid.uuid4().hex
                registry[key] = {'label': name(patch.get('new_name')), 'source': 'computer', 'index': slot}
                patch = dict(patch, speaker_key=key)
            for field in ('text', 'start', 'end', 'speaker_key', 'overlap'):
                if field in patch:
                    row[field] = patch[field]
            if not isinstance(row['text'], str) or not row['text'].strip():
                raise ValueError('A transcript block cannot be empty.')
            if (not bounded_number(row['start'], document['duration']) or not bounded_number(row['end'], document['duration'])
                    or not 0 <= row['start'] < row['end'] <= document['duration']):
                raise ValueError('Choose a start and end inside this recording, with the end after the start.')
            if row['speaker_key'] not in registry or registry[row['speaker_key']]['source'] != row['source']:
                raise ValueError('Keep microphone and computer sources separate.')
            if 'speaker_name' in patch:
                registry[row['speaker_key']]['label'] = name(patch['speaker_name'])
            row['corrected'] = True
            row['state'] = 'done'
            row.pop('words', None)
            if operation == 'split':
                at, character = data.get('at'), data.get('character')
                if (not bounded_number(at, document['duration']) or not row['start'] < at < row['end']
                        or type(character) is not int or not 0 < character < len(row['text'])):
                    raise ValueError('Place the playhead inside the block and the text cursor between words.')
                if row['text'][character - 1].isalnum() and row['text'][character].isalnum():
                    raise ValueError('Place the text cursor between words, not inside a word.')
                left, right = row['text'][:character].strip(), row['text'][character:].strip()
                if not left or not right:
                    raise ValueError('Both sides of a split need text.')
                second = dict(row, line_id=uuid.uuid4().hex, start=at, text=right)
                row.update(end=at, text=left)
                current['lines'].insert(index + 1, second)
            elif operation == 'merge':
                candidate = next((i for i in range(index + 1, len(current['lines']))
                                  if current['lines'][i]['source'] == row['source']), None)
                if candidate is None:
                    raise ValueError('There is no following block from this audio source.')
                following = current['lines'].pop(candidate)
                row.update(text=row['text'].rstrip() + ' ' + following['text'].lstrip(),
                           end=max(row['end'], following['end']))
        else:
            raise ValueError('Unknown correction action.')
        current['lines'].sort(key=lambda row: row['start'])
        validate_state(current, document['duration'])
        document['history'].append(document['state'])
        document['history'] = document['history'][-HISTORY:]
        document['future'] = []
        document['state'] = current
    document['updated_at'] = time.time()
    document['history'] = document['history'][-HISTORY:]
    document['future'] = document['future'][-HISTORY:]
    while len(json.dumps(document, ensure_ascii=False).encode('utf-8')) > LIMIT and document['history']:
        document['history'].pop(0)
    if len(json.dumps(document, ensure_ascii=False).encode('utf-8')) > LIMIT:
        raise ValueError('Corrections exceed the local storage limit.')
    atomic_json(path, document)
