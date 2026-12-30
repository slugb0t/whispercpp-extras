# SPDX-License-Identifier: MIT
"""Saved recordings, safety boundaries, storage policies and retry without real devices."""
import base64
import array
import io
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
import wave

import pytest

from dictate_library import Library, parse_transcript
from dictate_recorder_api import RecorderAPI


def wav(path, seconds=2, channels=2):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\x88\x13' * int(seconds * 16000) * channels)


@pytest.fixture
def saved(tmp_path):
    root = tmp_path / 'recordings'
    folder = root / '2026-12-28 10-32 Test call'
    folder.mkdir(parents=True)
    wav(folder / 'piece-0001.wav')
    wav(folder / 'piece-0002.wav', seconds=3)
    (folder / 'transcript.md').write_text('# Test call\n\nRecorded 2026-12-28 10:32, 0:05 long.\n\n'
        '**0:00 You:** First part.\n\n**0:02 Others:** Second part.\n\n', encoding='utf-8')
    return Library(root), folder


def test_existing_folder_loads_without_conversion(saved):
    lib, folder = saved
    before = {p.name:p.read_bytes() for p in folder.iterdir()}
    row = lib.listing()['recordings'][0]
    detail = lib.detail(row['id'])
    assert detail['title'] == 'Test call' and detail['date'] == '2026-12-28 10:32'
    assert detail['seconds'] == 5
    assert [p['start'] for p in detail['pieces']] == [0, 2]
    assert [l['start'] for l in detail['lines']] == [0, 2]
    assert {p.name:p.read_bytes() for p in folder.iterdir()} == before


def test_real_clock_formats_multiline_and_missing_text():
    lines = parse_transcript('**0:09 You:** First\ncontinued\n\n**12:15 Others:** _(not transcribed yet)_\n\n'
                             '**1:02:03:** _(no transcript: offline. The audio is in piece-0001.wav)_\n')
    assert [l['start'] for l in lines] == [9, 735, 3723]
    assert [l['state'] for l in lines] == ['done', 'waiting', 'missing']
    assert lines[0]['text'] == 'First\ncontinued'


def test_rename_keep_and_export_preserve_original_files(saved):
    lib, folder = saved
    original = (folder / 'transcript.md').read_bytes()
    lib.rename(folder.name, '<A title>')
    lib.keep(folder.name, True)
    detail = lib.detail(folder.name)
    assert detail['title'] == '<A title>' and detail['keep']
    assert detail['text'].startswith('# <A title>\n')
    assert (folder / 'transcript.md').read_bytes() == original


@pytest.mark.parametrize('name', ['..', '.', '../other', '..\\other', 'C:other', '', None])
def test_folder_traversal_is_refused(saved, name):
    lib, _ = saved
    with pytest.raises(ValueError):
        lib.detail(name)


@pytest.mark.parametrize('name', ['../transcript.md', 'transcript.md', 'piece-0001.wav/..'])
def test_audio_accepts_only_known_piece_filenames(saved, name):
    lib, folder = saved
    with pytest.raises(ValueError):
        lib.audio(folder.name, name)


def test_audio_is_the_exact_original_wav(saved):
    lib, folder = saved
    data = lib.audio(folder.name, 'piece-0002.wav')
    assert base64.b64decode(data['audio']) == (folder/'piece-0002.wav').read_bytes()


@pytest.mark.parametrize('left,right,expected', [(12000, 0, 6000), (0, 12000, 6000),
                                                (32767, 32767, 32767), (-32768, -32768, -32768)])
def test_merged_playback_contains_both_sources_without_clipping_or_changing_files(saved, left, right, expected):
    lib, folder = saved
    path = folder / 'piece-0001.wav'
    import struct
    with wave.open(str(path), 'wb') as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(struct.pack('<hh', left, right) * 160)
    before = path.read_bytes()
    result = lib.audio(folder.name, path.name, 'merged')
    with wave.open(io.BytesIO(base64.b64decode(result['audio'])), 'rb') as output:
        assert output.getnchannels() == 1 and output.getframerate() == 16000
        assert output.getnframes() == 160
        assert struct.unpack('<h', output.readframes(1))[0] == expected
    assert path.read_bytes() == before
    assert base64.b64decode(lib.audio(folder.name, path.name, 'separated')['audio']) == before


def test_mono_audio_plays_unchanged_in_both_modes(saved):
    lib, folder = saved
    path = folder / 'piece-0001.wav'
    wav(path, channels=1)
    before = path.read_bytes()
    for mode in ('merged', 'separated'):
        assert base64.b64decode(lib.audio(folder.name, path.name, mode)['audio']) == before


def test_playback_preference_preserves_appearance_and_storage(saved):
    lib, folder = saved
    assert lib.settings()['playback'] == 'merged'
    lib.save_preferences('dark', 'compact')
    lib.save_settings(90)
    lib.save_playback('separated')
    lib.save_preferences('light', 'comfortable')
    result = Library(lib.root).settings()
    assert result['playback'] == 'separated' and result['retention'] == 90
    assert result['appearance'] == 'light'
    with pytest.raises(ValueError):
        lib.save_playback('unknown')
    with pytest.raises(ValueError):
        lib.audio(folder.name, 'piece-0001.wav', 'unknown')
    assert lib.settings()['playback'] == 'separated'


def test_waveform_samples_original_audio_and_keeps_a_continuous_duration(saved):
    lib, folder = saved
    result=lib.waveform(folder.name,points=20)
    assert result['seconds']==5
    assert len(result['peaks'])==20
    assert all(peak==pytest.approx(5000/32768,abs=.0001) for peak in result['peaks'])
    assert len(lib.waveform(folder.name,points=8)['peaks'])==8


def test_waveform_cache_refreshes_when_a_piece_changes(saved):
    lib, folder=saved
    first=lib.waveform(folder.name)
    wav(folder/'piece-0002.wav',seconds=1)
    second=lib.waveform(folder.name)
    assert first['seconds']==5 and second['seconds']==3


def test_waveform_of_missing_or_corrupt_audio_is_safe(saved):
    lib,folder=saved
    (folder/'piece-0002.wav').write_bytes(b'broken')
    assert lib.waveform(folder.name)['peaks']==[]
    (folder/'piece-0002.wav').unlink()
    (folder/'piece-0001.wav').unlink()
    assert lib.waveform(folder.name)=={'peaks':[],'seconds':0}


def test_appearance_and_retention_settings_preserve_each_other(saved):
    lib,_=saved
    lib.save_settings(90)
    lib.save_preferences('dark','compact')
    assert lib.settings()['retention']==90
    lib.save_settings(0)
    assert lib.settings()['appearance']=='dark'
    assert lib.settings()['density']=='compact'
    reloaded=Library(lib.root)
    assert reloaded.settings()['appearance']=='dark' and reloaded.settings()['retention']==0


@pytest.mark.parametrize('appearance,density',[('unknown','compact'),('light','tiny')])
def test_invalid_appearance_preferences_do_not_change_storage_settings(saved,appearance,density):
    lib,_=saved
    lib.save_settings(90)
    with pytest.raises(ValueError):lib.save_preferences(appearance,density)
    assert lib.settings()['retention']==90


def test_delete_restore_handles_a_folder_name_collision(saved):
    lib, folder = saved
    original = (folder/'transcript.md').read_bytes()
    lib.remove(folder.name)
    assert not lib.listing()['recordings']
    row = lib.listing(True)['recordings'][0]
    folder.mkdir()
    (folder/'unrelated.txt').write_text('keep')
    result = lib.restore(row['id'])
    assert result['id'].endswith('(restored 2)')
    assert (lib.root/result['id']/'transcript.md').read_bytes() == original
    assert (folder/'unrelated.txt').read_text() == 'keep'


def test_active_recording_cannot_be_deleted(saved):
    lib, folder = saved
    lib.active = lambda:[folder]
    with pytest.raises(ValueError, match='finished'):
        lib.remove(folder.name)
    assert folder.exists()


def test_audio_retention_is_opt_in_and_preserves_kept_and_active_files(saved):
    lib, folder = saved
    old = time.time()-60*86400
    for p in folder.glob('*.wav'):
        os.utime(p,(old,old))
    lib.cleanup()
    assert len(list(folder.glob('*.wav'))) == 2
    assert lib.retention_preview(30)['affected'][0]['id'] == folder.name
    lib.save_settings(30)
    lib.keep(folder.name,True)
    lib.cleanup()
    assert len(list(folder.glob('*.wav'))) == 2
    lib.keep(folder.name,False)
    lib.active=lambda:[folder]
    lib.cleanup()
    assert len(list(folder.glob('*.wav'))) == 2
    lib.active=lambda:[]
    (folder/'notes.txt').write_text('keep this too')
    lib.cleanup()
    assert not list(folder.glob('*.wav'))
    assert (folder/'transcript.md').exists() and (folder/'notes.txt').exists()
    assert lib.detail(folder.name)['seconds'] == 5


def test_deleted_recordings_expire_only_after_30_days(saved):
    lib, folder = saved
    lib.remove(folder.name)
    row=lib.listing(True)['recordings'][0]
    lib.clock=lambda:row['deleted_at']+29*86400
    lib.cleanup()
    assert lib.listing(True)['recordings']
    lib.clock=lambda:row['deleted_at']+31*86400
    lib.cleanup()
    assert not lib.listing(True)['recordings']


@pytest.mark.parametrize('days',[7,90])
def test_deleted_recordings_follow_the_chosen_period(saved,days):
    lib, folder = saved
    lib.save_preferences('dark','compact')
    assert lib.save_deleted_retention(days)['deleted_retention']==days
    assert Library(lib.root).settings()['appearance']=='dark'
    lib.save_settings(90)
    assert lib.settings()['deleted_retention']==days
    lib.remove(folder.name)
    row=lib.listing(True)['recordings'][0]
    lib.clock=lambda:row['deleted_at']+(days-1)*86400
    lib.cleanup()
    assert lib.listing(True)['recordings']
    lib.clock=lambda:row['deleted_at']+(days+1)*86400
    lib.cleanup()
    assert not lib.listing(True)['recordings']


def test_deleted_recordings_can_stay_until_removed_by_hand(saved):
    lib, folder = saved
    lib.save_deleted_retention(0)
    lib.remove(folder.name)
    row=lib.listing(True)['recordings'][0]
    lib.clock=lambda:row['deleted_at']+3650*86400
    lib.cleanup()
    assert lib.listing(True)['recordings']


@pytest.mark.parametrize('value',[True,-1,1,'7',None,[]])
def test_a_bad_deleted_period_is_refused_and_falls_back_to_30_days(saved,value):
    lib, _ = saved
    with pytest.raises(ValueError):
        lib.save_deleted_retention(value)
    lib.settings_path.write_text(json.dumps({'deleted_retention':value}),encoding='utf-8')
    assert lib.settings()['deleted_retention']==30


def test_shortening_the_deleted_period_needs_a_review_of_what_goes_now(saved):
    lib, folder = saved
    lib.remove(folder.name)
    row=lib.listing(True)['recordings'][0]
    api=RecorderAPI(lib.root)
    try:
        api.library.clock=lambda:row['deleted_at']+10*86400
        preview=api.dispatch('deleted-preview',{'days':7})
        assert [r['id'] for r in preview['affected']]==[row['id']]
        with pytest.raises(ValueError,match='Review'):
            api.dispatch('deleted-save',{'days':7})
        with pytest.raises(ValueError,match='changed'):
            api.dispatch('deleted-save',{'days':7,'confirm':True,'affected':[]})
        assert api.library.settings()['deleted_retention']==30 and lib.listing(True)['recordings']
        api.dispatch('deleted-save',{'days':90})
        api.dispatch('deleted-save',{'days':7,'confirm':True,'affected':[row['id']]})
        assert not lib.listing(True)['recordings']
    finally:
        api.close()


def test_corrupt_piece_is_reported_and_preserved(saved):
    lib, folder = saved
    path=folder/'piece-0003.wav'
    path.write_bytes(b'not a wav')
    assert lib.detail(folder.name)['audio_errors']
    lib.save_settings(30)
    assert not lib.retention_preview(30)['affected']
    assert path.read_bytes()==b'not a wav'


def test_bad_sidecar_is_reported_without_erasing_recording(saved):
    lib, folder = saved
    (folder/'.recorder.json').write_text('not json')
    listing=lib.listing()
    assert listing['errors'] and not listing['recordings']
    assert (folder/'transcript.md').exists()


def test_api_requires_explicit_policy_and_permanent_delete_confirmation(saved):
    lib, folder = saved
    api=RecorderAPI(lib.root)
    try:
        with pytest.raises(ValueError,match='Review'):
            api.dispatch('settings-save',{'days':30})
        with pytest.raises(ValueError,match='Confirm'):
            api.dispatch('purge',{'id':folder.name})
        assert api.dispatch('settings-save',{'days':0})['retention']==0
        with pytest.raises(ValueError):
            api.dispatch('unknown')
    finally:
        api.close()


def test_retry_only_replaces_missing_segments_and_keeps_a_backup(saved):
    lib, folder=saved
    path=folder/'transcript.md'
    original=path.read_text().replace('Second part.','_(no transcript: server offline. The audio is in piece-0002.wav)_')
    path.write_text(original,encoding='utf-8')
    calls=[]
    recordings=SimpleNamespace(unfinished=[],session=None,last=None,busy=lambda:False,
                              send_lock=threading.Lock(),transcribe=lambda wav,prompt:calls.append(wav) or 'Recovered words.')
    api=RecorderAPI(lib.root,recordings)
    try:
        api.dispatch('retry',{'id':folder.name})
        until=time.monotonic()+5
        while api.jobs[folder.name]['running'] and time.monotonic()<until:
            time.sleep(.01)
        assert not api.jobs[folder.name]['error']
        assert len(calls)==1
        assert 'First part.' in path.read_text() and 'Recovered words.' in path.read_text()
        assert list(folder.glob('transcript-before-retry-*.md'))[0].read_text()==original
    finally:
        api.close()


def test_retry_preserves_an_untimed_user_transcript(saved):
    lib,folder=saved
    path=folder/'transcript.md'
    path.write_text('# My edits\n\nA manually edited transcript.\n')
    recordings=SimpleNamespace(unfinished=[],session=None,last=None,busy=lambda:False,send_lock=threading.Lock())
    api=RecorderAPI(lib.root,recordings)
    try:
        api.dispatch('retry',{'id':folder.name})
        until=time.monotonic()+5
        while api.jobs[folder.name]['running'] and time.monotonic()<until:time.sleep(.01)
        assert 'preserved' in api.jobs[folder.name]['error']
        assert 'manually edited' in path.read_text()
    finally:api.close()
