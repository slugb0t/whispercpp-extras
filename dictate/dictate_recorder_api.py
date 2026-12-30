# SPDX-License-Identifier: MIT
"""Recorder actions used by the web window. Runs in the tray process, away from the hotkey thread."""
from __future__ import annotations

import logging
import array
import os
import re
import threading
import time
import uuid
import wave

from dictate_library import Library, parse_transcript
from dictate_recorder import Meter, NO_SOURCE, Piece, WasapiBackend
from dictate_recordings import channel, mono_wav, sound_start, transcript_text, Line

log = logging.getLogger('dictate')


class RecorderAPI:
    def __init__(self, root, recordings=None, open_path=None, backend=WasapiBackend):
        self.recordings = recordings
        self.open_path = open_path
        self.backend = backend
        self.meter = None
        self.meter_lock = threading.RLock()
        self.jobs = {}
        self.job_lock = threading.RLock()
        self.library = Library(root, active=self.active)
        self.closed = threading.Event()
        self.last_meter = 0
        threading.Thread(target=self._maintenance, daemon=True, name='recorder-maintenance').start()

    def active(self):
        sessions = list(self.recordings.unfinished) if self.recordings else []
        folders = [s.folder for s in sessions if not s.finished.is_set()]
        with self.job_lock:
            folders += [self.library.root / name for name, job in self.jobs.items() if job['running']]
        return folders

    def session(self, recording=None):
        if not self.recordings:
            return None
        sessions = list(self.recordings.unfinished)
        for s in (self.recordings.session, self.recordings.last):
            if s and s not in sessions:
                sessions.append(s)
        return next((s for s in sessions if recording is None or s.folder.name == recording), None)

    def live(self):
        s = self.session()
        if not s:
            return {'session': None}
        st = s.status()
        return {'session': {'id': s.folder.name, 'title': self.library.metadata(s.folder).get('title') or s.title,
                            **st, 'lines': [{'time': stamp, 'who': who, 'text': text, 'state': state}
                                           for stamp, who, text, state in s.snapshot()]}}

    def dispatch(self, action, data=None):
        data = data or {}
        if not isinstance(data, dict):
            raise ValueError('Invalid recorder request.')
        recording = data.get('id')
        lib = self.library
        if action == 'list':
            return lib.listing(bool(data.get('deleted')))
        if action == 'detail':
            result = lib.detail(recording)
            s = self.session(recording)
            result['live'] = s.status() if s else None
            result['retry'] = dict(self.jobs.get(recording, {}))
            return result
        if action == 'correct':
            return lib.correct(recording, data)
        if action == 'audio':
            return lib.audio(recording, data.get('name'), data.get('mode', 'separated'))
        if action == 'waveform':
            return lib.waveform(recording, data.get('points', 160))
        if action == 'rename':
            return lib.rename(recording, data.get('title', ''))
        if action == 'keep':
            return lib.keep(recording, data.get('keep'))
        if action == 'delete':
            return lib.remove(recording)
        if action == 'restore':
            return lib.restore(recording)
        if action == 'purge':
            if data.get('confirm') is not True:
                raise ValueError('Confirm permanent deletion first.')
            return lib.purge(recording)
        if action == 'files':
            folder = lib.folder(recording, bool(data.get('deleted'))) if recording else lib.root
            folder.mkdir(parents=True, exist_ok=True)
            if self.open_path:
                self.open_path(folder)
            return {'ok': True}
        if action == 'settings':
            return lib.settings()
        if action == 'preferences-save':
            return lib.save_preferences(data.get('appearance'), data.get('density'))
        if action == 'playback-save':
            return lib.save_playback(data.get('mode'))
        if action == 'retention-preview':
            return lib.retention_preview(data.get('days'))
        if action == 'settings-save':
            if data.get('days') and data.get('confirm') is not True:
                raise ValueError('Review affected recordings before enabling audio cleanup.')
            preview = lib.retention_preview(data.get('days'))
            if data.get('days') and sorted(data.get('affected', [])) != sorted(r['id'] for r in preview['affected']):
                raise ValueError('The affected recordings changed. Review the cleanup preview again.')
            result = lib.save_settings(data.get('days'))
            lib.cleanup()
            return result
        if action == 'deleted-preview':
            return lib.deleted_preview(data.get('days'))
        if action == 'deleted-save':
            affected = sorted(r['id'] for r in lib.deleted_preview(data.get('days'))['affected'])
            if affected and data.get('confirm') is not True:
                raise ValueError('Review affected recordings before shortening this period.')
            if affected != sorted(data.get('affected', [])):
                raise ValueError('The affected recordings changed. Review them again.')
            result = lib.save_deleted_retention(data.get('days'))
            lib.cleanup()
            return result
        if action == 'live':
            return self.live()
        if action == 'devices':
            with self.meter_lock:
                backend = self.backend()
                try:
                    choices = backend.choices()
                finally:
                    backend.close()
                choices.update(mic_selected=self.recordings.mic if self.recordings else '',
                               system_selected=self.recordings.speakers if self.recordings else '')
                return choices
        if action == 'meter-start':
            with self.meter_lock:
                self.close_meter()
                if self.recordings and self.recordings.recording:
                    raise ValueError('A recording is already running. Open Show recording.')
                self.meter = Meter(data.get('mic', ''), data.get('system', ''), self.backend())
                self.meter.own_backend = True
                try:
                    self.meter.start()
                except Exception:
                    self.close_meter()
                    raise
                self.last_meter = time.monotonic()
                return self.meter_status()
        if action == 'meter':
            with self.meter_lock:
                self.last_meter = time.monotonic()
                return self.meter_status()
        if action == 'meter-stop':
            self.close_meter()
            return {'ok': True}
        if action == 'start':
            if not self.recordings:
                raise ValueError('The Recorder is not available in this app.')
            with self.meter_lock:
                self.close_meter()
                s = self.recordings.start(mic=data.get('mic', ''), speakers=data.get('system', ''),
                                          name=str(data.get('title', ''))[:120], prompt=str(data.get('topics', ''))[:4000])
            return {'id': s.folder.name}
        if action == 'stop':
            s = self.recordings.session if self.recordings else None
            if not s or recording != s.folder.name:
                raise ValueError('This recording is no longer running.')
            self.recordings.stop()
            return {'id': s.folder.name}
        if action == 'retry':
            return self.retry(recording)
        raise ValueError('Unknown recorder action.')

    def meter_status(self):
        return {'levels': self.meter.levels() if self.meter else {},
                'errors': dict(self.meter.errors) if self.meter else {}}

    def close_meter(self):
        with self.meter_lock:
            meter, self.meter = self.meter, None
            if meter:
                meter.close()

    def window_closed(self):
        self.close_meter()  # Closing a window never stops a recording.

    def close(self):
        self.closed.set()
        self.close_meter()

    def _maintenance(self):
        last_cleanup = 0
        while not self.closed.wait(5):
            if self.meter and time.monotonic() - self.last_meter > 10:
                self.close_meter()
            if time.monotonic() - last_cleanup >= 3600:
                last_cleanup = time.monotonic()
                try:
                    self.library.cleanup()
                except Exception:
                    log.exception('Recorder cleanup could not finish; saved files remain in place')

    def retry(self, recording):
        if not self.recordings:
            raise ValueError('Transcription is not available.')
        with self.library.lock, self.job_lock:
            folder = self.library.folder(recording)
            self.library.assert_idle(folder)
            detail = self.library.detail(recording)
            if not detail['pieces'] or detail['audio_errors'] or detail['partial']:
                raise ValueError('The saved audio must be complete and readable before retrying.')
            self.jobs[recording] = {'running': True, 'error': None}
            threading.Thread(target=self._retry, args=(recording, detail), daemon=True,
                             name='recorder-retry').start()
        return {'ok': True}

    def _retry(self, recording, detail):
        folder = self.library.folder(recording)
        original = self.library.transcript(folder)
        path = self.library.safe_file(folder, 'transcript.md')
        try:
            parsed = parse_transcript(original)
            if original.strip() and not parsed:
                raise ValueError('This transcript has no timestamped segments. Its existing text was preserved.')
            replacements = {}
            new_lines = []
            for info in detail['pieces']:
                piece = Piece(int(info['name'][6:-4]), folder / info['name'], info['start'], info['seconds'])
                for c, who in enumerate(('You', 'Others')):
                    candidates = [line for line in parsed if line['state'] != 'done' and
                                  line['who'] in ('', who) and
                                  (info['name'] in line['text'] if re.search(r'piece-\d+\.wav', line['text']) else
                                   int(piece.start) <= line['start'] < max(int(piece.start)+1, int(piece.start+piece.seconds)))]
                    if parsed and not candidates:
                        continue
                    samples = channel(piece.path, c) if info['channels'] == 2 else None
                    if info['channels'] == 1:
                        if c:
                            continue
                        with wave.open(str(piece.path), 'rb') as wav:
                            samples = array.array('h', wav.readframes(wav.getnframes()))
                    start = sound_start(samples)
                    if start is None:
                        text = ''
                    else:
                        while self.recordings.busy and self.recordings.busy() and not self.closed.wait(.2):
                            pass
                        if self.closed.is_set():
                            raise ValueError('Retry was stopped when the app closed. Audio is saved.')
                        with self.recordings.send_lock:
                            text = self.recordings.transcribe(mono_wav(samples), '')
                    for line in candidates:
                        replacement = replacements.setdefault((line['begin'], line['end']), [])
                        if text:
                            replacement.append(f"**{line['time']} {who}:** {text}\n\n")
                    if not parsed:
                        new_lines.append(Line(piece, c, piece.start + (start or 0), text=text, state='done'))
            if parsed:
                updated = original
                for (begin, end), texts in sorted(replacements.items(), reverse=True):
                    updated = updated[:begin] + ''.join(texts) + updated[end:]
            else:
                from datetime import datetime
                try:
                    started = datetime.strptime(folder.name[:16], '%Y-%m-%d %H-%M')
                except ValueError:
                    started = datetime.fromtimestamp(min((folder / p['name']).stat().st_mtime for p in detail['pieces']))
                new_lines.sort(key=lambda line: line.start)
                updated = transcript_text(detail['title'], started, ('saved microphone', 'saved computer sound'),
                                          new_lines, detail['seconds'])
            with self.library.lock:
                if self.library.transcript(folder) != original:
                    raise ValueError('The transcript changed during retry. Its edits were preserved; retry again.')
                if original:
                    backup = self.library.safe_file(folder, 'transcript-before-retry-' + uuid.uuid4().hex + '.md')
                    backup.write_text(original, encoding='utf-8')
                tmp = path.with_name('transcript-' + uuid.uuid4().hex + '.tmp')
                try:
                    tmp.write_text(updated, encoding='utf-8')
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
        except Exception as e:
            self.jobs[recording]['error'] = str(e)
            log.warning('Recorder retry could not finish: %s', e)
        finally:
            self.jobs[recording]['running'] = False
