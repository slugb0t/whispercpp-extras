# SPDX-License-Identifier: MIT
"""Local recordings, including older folders containing only WAV pieces and transcript.md.

Renaming and Keep use a small sidecar. The original transcript and audio stay intact.
Delete moves the whole folder into .deleted; automatic audio retention is off by default.
No audio is joined or converted on disk: the window plays the original pieces in order.
"""
from __future__ import annotations

import base64
import array
import io
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
import wave
from pathlib import Path

from dictate_speakers import SPEAKERS, export_lines, load_analysis
from dictate_corrections import CORRECTIONS, update as update_corrections, view as corrected_view

META = '.recorder.json'
LINE = re.compile(r'^\*\*((?:\d+:)?\d{1,2}:\d{2})(?: (You|Others))?:\*\*\s*', re.M)


def linked(path):
    return path.is_symlink() or getattr(path, 'is_junction', lambda: False)()


def seconds(stamp: str) -> float:
    value = 0
    for part in stamp.split(':'):
        value = value * 60 + int(part)
    return float(value)


def parse_transcript(text: str) -> list[dict]:
    matches = list(LINE.finditer(text))
    lines = []
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[match.end():end].strip()
        state = 'missing' if body.startswith('_(no transcript:') else 'waiting' if body == '_(not transcribed yet)_' else 'done'
        lines.append({'start': seconds(match[1]), 'time': match[1], 'who': match[2] or '',
                      'text': body, 'state': state, 'begin': match.start(), 'end': end})
    return lines


def atomic_json(path: Path, value: dict) -> None:
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

DELETED_DAYS = (0, 7, 30, 90)  # 0: until deleted by hand


class Library:
    def __init__(self, root, active=lambda: (), clock=time.time):
        self.root = Path(root).resolve()
        self.deleted = self.root / '.deleted'
        self.settings_path = self.root.parent / 'recorder-settings.json'
        self.active = active
        self.clock = clock
        self.lock = threading.RLock()
        self.waveforms = {}

    def folder(self, recording: str, deleted=False) -> Path:
        if not isinstance(recording, str) or not recording or recording.startswith('.') or any(c in recording for c in '/\\:'):
            raise ValueError('Choose a recording from the library.')
        base = self.deleted if deleted else self.root
        path = base / recording
        if linked(path) or linked(base) or path.resolve().parent != base.resolve() or not path.is_dir():
            raise ValueError('This recording is no longer available. Refresh the library.')
        return path

    @staticmethod
    def safe_file(folder, name):
        path = folder / name
        if linked(path) or path.resolve().parent != folder.resolve():
            raise ValueError('This recording contains a file link outside its folder.')
        return path

    def metadata(self, folder):
        path = self.safe_file(folder, META)
        if not path.exists():
            return {}
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('The recording metadata is unreadable.')
        if 'title' in value and not isinstance(value['title'], str):
            raise ValueError('The recording name in its metadata is unreadable.')
        if value.get('deleted_at') is not None and (type(value['deleted_at']) not in (int, float)
                                                   or not math.isfinite(value['deleted_at'])):
            raise ValueError('The deletion date in this recording is unreadable.')
        return value

    def set_metadata(self, folder, **updates):
        data = self.metadata(folder)
        data.update(updates)
        atomic_json(self.safe_file(folder, META), data)

    def busy(self, folder):
        return folder.resolve() in {Path(p).resolve() for p in self.active()}

    def assert_idle(self, folder):
        if self.busy(folder):
            raise ValueError('Wait until this recording and its transcript have finished.')

    def transcript(self, folder):
        path = self.safe_file(folder, 'transcript.md')
        return path.read_text(encoding='utf-8-sig') if path.exists() else ''

    def pieces(self, folder):
        pieces, start, errors = [], 0.0, []
        paths = [p for p in folder.glob('piece-*.wav') if re.fullmatch(r'piece-\d+\.wav', p.name)]
        for path in sorted(paths, key=lambda p: int(p.stem[6:])):
            try:
                self.safe_file(folder, path.name)
                with wave.open(str(path), 'rb') as wav:
                    duration = wav.getnframes() / wav.getframerate()
                    channels = wav.getnchannels()
                    if wav.getsampwidth() != 2 or channels not in (1, 2):
                        raise ValueError('Unsupported audio format')
                pieces.append({'name': path.name, 'start': start, 'seconds': duration,
                               'bytes': path.stat().st_size, 'channels': channels})
                start += duration
            except (OSError, EOFError, wave.Error, ValueError) as e:
                errors.append(f'{path.name}: {e}')
        return pieces, errors

    def detail(self, recording, deleted=False):
        folder = self.folder(recording, deleted)
        meta = self.metadata(folder)
        text = self.transcript(folder)
        heading = re.search(r'^# (.+)$', text, re.M)
        title = meta.get('title') or (heading[1] if heading else recording)
        pieces, errors = self.pieces(folder)
        duration = sum(p['seconds'] for p in pieces)
        length = re.search(r', ((?:\d+:)?\d{1,2}:\d{2}) long\.', text)
        duration = max(duration, seconds(length[1]) if length else 0)
        original_lines = parse_transcript(text)
        lines, speaker_analysis = load_analysis(self.safe_file(folder, SPEAKERS), folder, pieces, text, original_lines)
        lines, corrections, speaker_options = corrected_view(self.safe_file(folder, CORRECTIONS), folder, pieces, text, lines, duration)
        exported = export_lines(title, text, original_lines, lines) if corrections['saved'] or speaker_analysis and speaker_analysis['status'] == 'ready' else text
        recorded = re.search(r'^Recorded (\d{4}-\d{2}-\d{2} \d{2}:\d{2})', text, re.M)
        duration = sum(p['seconds'] for p in pieces)
        length = re.search(r', ((?:\d+:)?\d{1,2}:\d{2}) long\.', text)
        missing = sum(l['state'] != 'done' for l in lines)
        partial = bool(list(folder.glob('piece-*.wav.part')))
        return {'id': recording, 'title': title, 'date': recorded[1] if recorded else recording[:16],
                'seconds': max(duration, seconds(length[1]) if length else 0),
                'bytes': sum(p['bytes'] for p in pieces), 'keep': bool(meta.get('keep')),
                'deleted_at': meta.get('deleted_at'), 'lines': lines, 'pieces': pieces,
                'text': self.export_text(title, exported), 'has_transcript': bool(text),
                'speaker_analysis': speaker_analysis,
                'corrections': corrections, 'speaker_options': speaker_options,
                'missing': missing, 'audio_errors': errors, 'partial': partial,
                'busy': self.busy(folder), 'search': title + '\n' + exported,
                'status': 'working' if self.busy(folder) else 'missing' if missing else 'ready' if text else 'no-transcript'}

    @staticmethod
    def export_text(title, text):
        if re.match(r'^# [^\n]+', text):
            return re.sub(r'^# [^\n]+', lambda m: '# ' + title, text, count=1)
        return '# ' + title + '\n\n' + text

    def listing(self, deleted=False):
        base = self.deleted if deleted else self.root
        rows, errors = [], []
        if linked(base):
            raise ValueError('The recordings folder cannot be a file link.')
        if base.exists():
            for folder in sorted(base.iterdir(), reverse=True):
                if folder.name.startswith('.') or not folder.is_dir():
                    continue
                try:
                    row = self.detail(folder.name, deleted)
                    if not row['has_transcript'] and not row['pieces'] and not row['audio_errors'] and not row['partial']:
                        continue
                    rows.append({k: v for k, v in row.items() if k not in ('lines', 'pieces', 'text')})
                except (OSError, ValueError) as e:
                    errors.append(f'{folder.name}: {e}')
        return {'recordings': rows, 'errors': errors, 'settings': self.settings()}

    def rename(self, recording, title):
        title = str(title).strip()
        if not title or len(title) > 120 or any(ord(c) < 32 for c in title):
            raise ValueError('Enter a recording name of 1 to 120 characters on one line.')
        with self.lock:
            self.set_metadata(self.folder(recording), title=title)
        return self.detail(recording)

    def correct(self, recording, data):
        with self.lock:
            folder = self.folder(recording)
            self.assert_idle(folder)
            pieces, errors = self.pieces(folder)
            if errors or list(folder.glob('piece-*.wav.part')):
                raise ValueError('Finish saving this recording before correcting it.')
            text = self.transcript(folder)
            lines, _ = load_analysis(self.safe_file(folder, SPEAKERS), folder, pieces, text, parse_transcript(text))
            duration = self.detail(recording)['seconds']
            update_corrections(self.safe_file(folder, CORRECTIONS), folder, pieces, text, lines, duration, data, atomic_json)
        return self.detail(recording)

    def keep(self, recording, keep):
        with self.lock:
            self.set_metadata(self.folder(recording), keep=bool(keep))
        return self.detail(recording)

    def remove(self, recording):
        with self.lock:
            folder = self.folder(recording)
            self.assert_idle(folder)
            self.deleted.mkdir(parents=True, exist_ok=True)
            if linked(self.deleted):
                raise ValueError('Recently deleted cannot be a file link.')
            self.set_metadata(folder, deleted_at=self.clock(), original=recording)
            destination = self.deleted / (uuid.uuid4().hex + ' ' + recording)
            os.rename(folder, destination)
        return {'ok': True}

    def restore(self, recording):
        with self.lock:
            folder = self.folder(recording, True)
            original = self.metadata(folder).get('original')
            if not isinstance(original, str) or not original or any(c in original for c in '/\\:') or original in ('.', '..'):
                raise ValueError('The original folder name is unavailable. Use Show files to recover it.')
            destination = self.root / original
            number = 2
            while destination.exists():
                destination = self.root / f'{original} (restored {number})'
                number += 1
            os.rename(folder, destination)
            self.set_metadata(destination, deleted_at=None)
        return {'id': destination.name}

    def purge(self, recording):
        with self.lock:
            folder = self.folder(recording, True)
            if not self.metadata(folder).get('deleted_at'):
                raise ValueError('Only a recording in Recently deleted can be removed permanently.')
            shutil.rmtree(folder)
        return {'ok': True}

    def audio(self, recording, name, mode='separated'):
        if not re.fullmatch(r'piece-\d+\.wav', str(name)):
            raise ValueError('Choose an audio piece from this recording.')
        folder = self.folder(recording)
        path = self.safe_file(folder, name)
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('This audio piece is too large for the player. Use Show files to listen.')
        with wave.open(str(path), 'rb') as wav:
            if wav.getsampwidth() != 2 or wav.getnchannels() not in (1, 2):
                raise ValueError('This audio format cannot be played here.')
        if mode not in ('merged', 'separated'):
            raise ValueError('Choose merged or separated playback.')
        data = path.read_bytes()
        if mode == 'merged':
            with wave.open(io.BytesIO(data), 'rb') as source:
                if source.getnchannels() == 2:
                    samples = array.array('h', source.readframes(source.getnframes()))
                    if sys.byteorder == 'big':
                        samples.byteswap()
                    mono = array.array('h', ((left + right) // 2 for left, right in zip(samples[::2], samples[1::2])))
                    if sys.byteorder == 'big':
                        mono.byteswap()
                    output = io.BytesIO()
                    with wave.open(output, 'wb') as target:
                        target.setnchannels(1)
                        target.setsampwidth(2)
                        target.setframerate(source.getframerate())
                        target.writeframes(mono.tobytes())
                    data = output.getvalue()
        return {'audio': base64.b64encode(data).decode('ascii')}

    def waveform(self, recording, points=160):
        """An overview sampled from the original PCM, with bounded reads even for long recordings."""
        if type(points) is not int or not 1 <= points <= 4096:
            raise ValueError('Choose between 1 and 4096 waveform samples.')
        folder = self.folder(recording)
        pieces, errors = self.pieces(folder)
        if errors:
            return {'peaks': [], 'seconds': 0}
        fingerprint = (points, tuple((p['name'], self.safe_file(folder, p['name']).stat().st_mtime_ns,
                                     p['bytes']) for p in pieces))
        with self.lock:
            cached = self.waveforms.get((recording, points))
            if cached and cached[0] == fingerprint:
                return cached[1]
        duration = sum(p['seconds'] for p in pieces)
        peaks = []
        if duration:
            piece_index, wav = -1, None
            try:
                for i in range(points):
                    at = duration * (i + .5) / points
                    index = next((n for n, p in enumerate(pieces)
                                  if p['start'] <= at < p['start'] + p['seconds']), len(pieces) - 1)
                    if index != piece_index:
                        if wav:
                            wav.close()
                        wav = wave.open(str(self.safe_file(folder, pieces[index]['name'])), 'rb')
                        piece_index = index
                    frame = min(wav.getnframes() - 1, max(0, int((at - pieces[index]['start']) * wav.getframerate())))
                    wav.setpos(frame)
                    samples = array.array('h', wav.readframes(min(512, wav.getnframes() - frame)))
                    if sys.byteorder == 'big':
                        samples.byteswap()
                    peaks.append(round(max((abs(x) for x in samples), default=0) / 32768, 4))
            finally:
                if wav:
                    wav.close()
        result = {'peaks': peaks, 'seconds': duration}
        with self.lock:
            if len(self.waveforms) >= 16:
                self.waveforms.pop(next(iter(self.waveforms)))
            self.waveforms[recording, points] = (fingerprint, result)
        return result

    def settings(self):
        if self.settings_path.is_symlink():
            raise ValueError('The recorder settings file cannot be a file link.')
        data = json.loads(self.settings_path.read_text(encoding='utf-8')) if self.settings_path.exists() else {}
        return {'retention': data.get('retention', 0) if data.get('retention') in (0, 30, 90) else 0,
                'deleted_retention': data['deleted_retention'] if type(data.get('deleted_retention')) is int and data['deleted_retention'] in DELETED_DAYS else 30,
                'appearance': data.get('appearance') if data.get('appearance') in ('light', 'dark', 'system') else 'system',
                'density': data.get('density') if data.get('density') in ('comfortable', 'compact') else 'comfortable',
                'playback': data.get('playback') if data.get('playback') in ('merged', 'separated') else 'merged'}

    def save_playback(self, mode):
        if mode not in ('merged', 'separated'):
            raise ValueError('Choose merged or separated playback.')
        with self.lock:
            settings = self.settings()
            settings['playback'] = mode
            self.root.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.settings_path, settings)
        return self.settings()

    def save_preferences(self, appearance, density):
        if appearance not in ('system', 'light', 'dark') or density not in ('comfortable', 'compact'):
            raise ValueError('Choose a supported appearance and history density.')
        with self.lock:
            settings = self.settings()
            settings.update(appearance=appearance, density=density)
            self.root.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.settings_path, settings)
        return self.settings()

    def retention_preview(self, days):
        if type(days) is not int or days not in (0, 30, 90):
            raise ValueError('Choose Never, 30 days or 90 days.')
        affected = []
        for row in self.listing()['recordings']:
            folder = self.folder(row['id'])
            pieces, errors = self.pieces(folder)
            newest = max((self.safe_file(folder, p['name']).stat().st_mtime for p in pieces), default=self.clock())
            if days and pieces and not errors and not row['keep'] and not row['busy'] and not row['partial'] and newest < self.clock() - days * 86400:
                affected.append({'id': row['id'], 'title': row['title'], 'bytes': row['bytes']})
        return {'days': days, 'affected': affected, 'bytes': sum(r['bytes'] for r in affected)}

    def save_settings(self, days):
        self.retention_preview(days)  # validate before saving
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            settings = self.settings()
            settings['retention'] = days
            atomic_json(self.settings_path, settings)
        return self.settings()

    def deleted_preview(self, days):
        """What is already past the period, so it would go as soon as the setting is saved."""
        if type(days) is not int or days not in DELETED_DAYS:
            raise ValueError('Choose 7, 30 or 90 days, or until you delete them.')
        affected = [{'id': row['id'], 'title': row['title'], 'bytes': row['bytes']}
                    for row in self.listing(True)['recordings']
                    if days and row['deleted_at'] and row['deleted_at'] < self.clock() - days * 86400]
        return {'days': days, 'affected': affected, 'bytes': sum(r['bytes'] for r in affected)}

    def save_deleted_retention(self, days):
        self.deleted_preview(days)  # validate before saving
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            settings = self.settings()
            settings['deleted_retention'] = days
            atomic_json(self.settings_path, settings)
        return self.settings()

    def cleanup(self):
        """Only known WAV files expire; transcripts and unknown files stay. Called after opt-in."""
        with self.lock:
            days = self.settings()['retention']
            if days:
                for row in self.retention_preview(days)['affected']:
                    folder = self.folder(row['id'])
                    self.assert_idle(folder)
                    for piece in self.pieces(folder)[0]:
                        self.safe_file(folder, piece['name']).unlink()
            for row in self.deleted_preview(self.settings()['deleted_retention'])['affected']:
                self.purge(row['id'])
