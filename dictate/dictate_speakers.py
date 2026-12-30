# SPDX-License-Identifier: MIT
"""Saved speaker annotations and timed text. Originals are never rewritten."""
from __future__ import annotations

import hashlib
import io
import json
import math
from pathlib import Path
import urllib.request
import uuid

SPEAKERS = '.speakers.json'


def transcript_digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def audio_signature(folder, pieces):
    return [{'name': p['name'], 'bytes': (folder / p['name']).stat().st_size,
             'mtime_ns': (folder / p['name']).stat().st_mtime_ns} for p in pieces]


def timed_transcribe(cfg, wav, opener=urllib.request.urlopen):
    """One existing Whisper request, with token timing enabled only for this request."""
    boundary = uuid.uuid4().hex
    fields = {'response_format': 'verbose_json', 'language': cfg['language'],
              'token_timestamps': 'true', 'no_timestamps': 'false', 'split_on_word': 'true'}
    if cfg.get('prompt'):
        fields['prompt'] = cfg['prompt']
    body = io.BytesIO()
    for name, value in fields.items():
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode())
    body.write(wav)
    body.write(f'\r\n--{boundary}--\r\n'.encode())
    headers = {'Content-Type': 'multipart/form-data; boundary=' + boundary}
    if cfg.get('api_key'):
        headers['Authorization'] = 'Bearer ' + cfg['api_key']
    request = urllib.request.Request(cfg['url'], data=body.getvalue(), headers=headers)
    with opener(request, timeout=cfg.get('timeout_seconds', 120)) as response:
        return json.load(response)


def words_from_response(response, offset=0):
    """Join subword tokens before assigning a voice, preserving the recognized text."""
    words = []
    for segment in response.get('segments', []):
        for token in segment.get('words', []):
            text = token.get('word', '')
            if not isinstance(text, str) or not text:
                continue
            start, end = token.get('start'), token.get('end')
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start <= end):
                raise ValueError('Whisper did not return usable word timing.')
            if words and not text[0].isspace():
                words[-1]['text'] += text
                words[-1]['end'] = max(words[-1]['end'], end + offset)
            else:
                words.append({'text': text, 'start': start + offset, 'end': end + offset})
    if not words:
        raise ValueError('No timed words were returned for the computer audio.')
    return words


def overlap(start, end, segment):
    return max(0, min(end, segment['end']) - max(start, segment['start']))


def overlap_intervals(turns):
    """Intervals with simultaneous distinct voices; a handoff is not overlap."""
    events = {}
    for turn in turns:
        if turn['end'] <= turn['start']:
            continue
        events.setdefault(turn['start'], []).append((turn['speaker'], 1))
        events.setdefault(turn['end'], []).append((turn['speaker'], -1))
    active, result, previous = {}, [], None
    for point in sorted(events):
        if previous is not None and point > previous and len(active) > 1:
            if result and result[-1]['end'] == previous:
                result[-1]['end'] = point
            else:
                result.append({'start': previous, 'end': point})
        for speaker, change in events[point]:
            active[speaker] = active.get(speaker, 0) + change
            if not active[speaker]:
                del active[speaker]
        previous = point
    return result


def build_analysis(folder, pieces, original_text, words, diarization):
    turns = diarization['exclusive_segments']
    raw = diarization['segments']
    simultaneous = overlap_intervals(raw)
    duration = float(diarization['duration'])
    order = list(dict.fromkeys(turn['speaker'] for turn in turns))
    labels = {speaker: index + 1 for index, speaker in enumerate(order)}
    # Very short model turns remain in the raw analysis but do not split a word.
    stable = [turn for turn in turns if turn['end'] - turn['start'] >= .2]
    groups = []
    for word in words:
        scores = {}
        for turn in stable:
            scores[turn['speaker']] = scores.get(turn['speaker'], 0) + overlap(word['start'], word['end'], turn)
        speaker = max(scores, key=scores.get) if scores and max(scores.values()) > 0 else None
        if speaker is None:
            nearest = min(stable, key=lambda t: min(abs(word['start'] - t['end']), abs(word['end'] - t['start'])), default=None)
            if nearest and min(abs(word['start'] - nearest['end']), abs(word['end'] - nearest['start'])) <= .15:
                speaker = nearest['speaker']
        slot = labels.get(speaker, 0)
        who = f'Speaker {slot}' if slot else 'Computer audio'
        overlapping = any(overlap(word['start'], word['end'], interval) > .05 for interval in simultaneous)
        if (groups and groups[-1]['speaker'] == speaker and word['start'] - groups[-1]['end'] <= 1.2
                and groups[-1]['overlap'] == overlapping
                and word['end'] - groups[-1]['start'] <= 20):
            groups[-1]['text'] += word['text']
            groups[-1]['end'] = max(groups[-1]['end'], word['end'])
        else:
            groups.append({'start': word['start'], 'end': word['end'], 'who': who,
                           'speaker': speaker, 'speaker_index': slot, 'source': 'computer',
                           'text': word['text'], 'overlap': overlapping, 'state': 'done'})
    for group in groups:
        group['text'] = group['text'].strip()
        group['time'] = stamp(group['start'])
    return {'schema': 1, 'model': diarization['model'], 'revision': diarization['revision'],
            'source': 'computer', 'duration': duration,
            'transcript_sha256': transcript_digest(original_text),
            'audio': audio_signature(folder, pieces),
            'speakers': [{'id': speaker, 'label': f'Speaker {slot}', 'index': slot} for speaker, slot in labels.items()],
            'lines': groups, 'turns': raw, 'exclusive_turns': turns,
            'overlap_intervals': simultaneous, 'overlap_policy': 'simultaneous-voices'}


def stamp(value):
    value = max(0, int(value))
    return f'{value // 3600}:{value // 60 % 60:02}:{value % 60:02}' if value >= 3600 else f'{value // 60}:{value % 60:02}'


def load_analysis(path, folder, pieces, original_text, original_lines):
    """Invalid/stale annotations never hide the original conversation."""
    if not path.exists():
        return original_lines, None
    try:
        if path.stat().st_size > 5 * 1024 * 1024:
            raise ValueError('Speaker annotations exceed the size limit.')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('schema') != 1 or data.get('source') != 'computer':
            raise ValueError('Unsupported speaker annotations.')
        if data['transcript_sha256'] != transcript_digest(original_text):
            return original_lines, {'status': 'stale', 'speakers': []}
        expected = {entry['name']: entry for entry in data['audio']}
        if any(expected.get(entry['name']) != entry for entry in audio_signature(folder, pieces)):
            return original_lines, {'status': 'stale', 'speakers': []}
        duration = data['duration']
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            raise ValueError('Invalid speaker duration.')
        speakers = data['speakers']
        if not isinstance(speakers, list) or not 1 <= len(speakers) <= 20:
            raise ValueError('Invalid speaker list.')
        for speaker in speakers:
            if (type(speaker['index']) is not int or not 1 <= speaker['index'] <= 20
                    or not isinstance(speaker['label'], str) or len(speaker['label']) > 80):
                raise ValueError('Invalid speaker label.')
        lines = data['lines']
        if not isinstance(lines, list) or not 1 <= len(lines) <= 50000:
            raise ValueError('Invalid speaker text.')
        for row in lines:
            if (type(row['start']) not in (int, float) or type(row['end']) not in (int, float)
                    or not math.isfinite(row['start']) or not math.isfinite(row['end'])
                    or not 0 <= row['start'] <= row['end'] <= duration + .1
                    or not isinstance(row['text'], str) or len(row['text']) > 20000
                    or not isinstance(row['who'], str) or len(row['who']) > 80
                    or type(row['speaker_index']) is not int or not 0 <= row['speaker_index'] <= 20):
                raise ValueError('Invalid speaker text.')
            row['time'] = stamp(row['start'])
            row['state'] = 'done'
        # Untranscribed/waiting computer paragraphs stay visible if recovery is needed.
        retained = [dict(row) for row in original_lines if row['who'] != 'Others' or row['state'] != 'done']
        merged = sorted(retained + lines, key=lambda row: row['start'])
        return merged, {'status': 'ready', 'speakers': speakers, 'source': 'computer', 'estimated': True}
    except (OSError, ValueError, KeyError, TypeError):
        return original_lines, {'status': 'invalid', 'speakers': []}


def export_lines(title, original_text, original_lines, lines):
    heading = original_text[:original_lines[0]['begin']] if original_lines else '# ' + title + '\n\n'
    return heading + 'Speaker labels are estimated from computer audio.\n\n' + '\n\n'.join(
        f"**{row['time']} {row['who']}:** {row['text']}" for row in lines) + '\n'
