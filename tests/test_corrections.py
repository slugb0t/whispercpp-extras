# SPDX-License-Identifier: MIT
"""Local corrections preserve originals and survive analysis changes with Undo."""
import json
import wave

import pytest

from dictate_corrections import CORRECTIONS
from dictate_library import Library, atomic_json
from dictate_speakers import SPEAKERS, build_analysis


@pytest.fixture
def conversation(tmp_path):
    folder=tmp_path/'2026-12-29 12-00 Review'
    folder.mkdir()
    with wave.open(str(folder/'piece-0001.wav'),'wb') as audio:
        audio.setnchannels(2);audio.setsampwidth(2);audio.setframerate(16000);audio.writeframes(b'\0\0\0\0'*64000)
    original='# Review\n\nRecorded 2026-12-29 12:00, 0:04 long.\n\n**0:00 You:** My words.\n\n**0:01 Others:** Computer words.\n'
    (folder/'transcript.md').write_text(original,encoding='utf-8')
    lib=Library(tmp_path)
    turns=[{'start':1.,'end':2.2,'speaker':'A'},{'start':2.2,'end':4.,'speaker':'B'}]
    words=[{'text':' First computer words.','start':1.,'end':2.}, {'text':' Second voice.','start':2.3,'end':3.8}]
    result={'duration':4.,'model':'fixture','revision':'fixture','segments':turns,'exclusive_segments':turns}
    atomic_json(folder/SPEAKERS,build_analysis(folder,lib.pieces(folder)[0],lib.transcript(folder),words,result))
    return lib,folder,original


def command(lib,folder,operation,**data):
    detail=lib.detail(folder.name)
    return lib.correct(folder.name,{'operation':operation,'revision':detail['corrections']['revision'],**data})


def test_edit_reassign_rename_and_persistent_undo_redo(conversation):
    lib,folder,original=conversation
    detail=lib.detail(folder.name);row=detail['lines'][1];speaker=detail['lines'][2]['speaker_key']
    edited=command(lib,folder,'edit',line_id=row['line_id'],patch={'text':'Correct words.','speaker_key':speaker,'overlap':True})
    assert edited['lines'][1]['who']=='Speaker 2' and edited['lines'][1]['text']=='Correct words.'
    assert edited['lines'][1]['overlap'] and edited['lines'][1]['corrected']
    renamed=command(lib,folder,'rename',speaker_key=speaker,name='Morgan')
    assert sum(row['who']=='Morgan' for row in renamed['lines'])==2
    assert 'Morgan' in renamed['text'] and 'Correct words.' in renamed['search']
    reopened=Library(lib.root)
    assert reopened.detail(folder.name)['corrections']['undo']==2
    undo=command(reopened,folder,'undo')
    assert undo['lines'][1]['who']=='Speaker 2' and undo['corrections']['redo']==1
    redo=command(reopened,folder,'redo')
    assert redo['lines'][1]['who']=='Morgan'
    assert (folder/'transcript.md').read_text(encoding='utf-8')==original


def test_split_and_merge_have_independent_undo(conversation):
    lib,folder,_=conversation
    row=lib.detail(folder.name)['lines'][1]
    split=command(lib,folder,'split',line_id=row['line_id'],at=1.5,character=6)
    assert [r['text'] for r in split['lines']][1:3]==['First','computer words.']
    assert split['lines'][1]['end']==1.5 and split['lines'][2]['start']==1.5
    merged=command(lib,folder,'merge',line_id=split['lines'][1]['line_id'])
    assert merged['lines'][1]['text']=='First computer words.'
    assert len(command(lib,folder,'undo')['lines'])==4
    assert len(command(lib,folder,'undo')['lines'])==3


def test_manual_edits_win_when_transcript_or_analysis_is_reprocessed(conversation):
    lib,folder,_=conversation
    row=lib.detail(folder.name)['lines'][1]
    command(lib,folder,'edit',line_id=row['line_id'],patch={'text':'Human correction.'})
    source=folder/'transcript.md'
    source.write_text(source.read_text().replace('Computer words.','New automatic wording.'),encoding='utf-8')
    detail=lib.detail(folder.name)
    assert detail['corrections']['source_changed']
    assert 'Human correction.' in detail['text'] and 'Human correction.' in detail['search']
    latest=command(lib,folder,'latest')
    assert 'New automatic wording.' in latest['text']
    assert 'Human correction.' in command(lib,folder,'undo')['text']


def test_new_speaker_and_source_boundary(conversation):
    lib,folder,_=conversation
    detail=lib.detail(folder.name);row=detail['lines'][1]
    updated=command(lib,folder,'edit',line_id=row['line_id'],patch={'speaker_key':'__new__','new_name':'Casey'})
    assert updated['lines'][1]['who']=='Casey'
    with pytest.raises(ValueError,match='sources separate'):
        command(lib,folder,'edit',line_id=row['line_id'],patch={'speaker_key':'microphone'})


@pytest.mark.parametrize('patch',[{'text':''},{'start':-1},{'end':100},{'start':float('nan')},{'overlap':'false'}])
def test_invalid_edits_do_not_create_a_correction_file(conversation,patch):
    lib,folder,_=conversation
    row=lib.detail(folder.name)['lines'][1]
    with pytest.raises(ValueError):command(lib,folder,'edit',line_id=row['line_id'],patch=patch)
    assert not (folder/CORRECTIONS).exists()


def test_stale_window_cannot_overwrite_a_new_correction(conversation):
    lib,folder,_=conversation
    detail=lib.detail(folder.name);row=detail['lines'][1]
    old=detail['corrections']['revision']
    command(lib,folder,'edit',line_id=row['line_id'],patch={'text':'Saved.'})
    with pytest.raises(ValueError,match='conversation changed'):
        lib.correct(folder.name,{'operation':'edit','revision':old,'line_id':row['line_id'],'patch':{'text':'Lost.'}})
    assert lib.detail(folder.name)['lines'][1]['text']=='Saved.'


def test_audio_retention_delete_restore_and_malformed_corrections(conversation):
    lib,folder,_=conversation
    row=lib.detail(folder.name)['lines'][1]
    command(lib,folder,'edit',line_id=row['line_id'],patch={'text':'Retained correction.'})
    (folder/'piece-0001.wav').unlink()
    assert 'Retained correction.' in lib.detail(folder.name)['text']
    lib.remove(folder.name)
    restored=lib.restore(lib.listing(True)['recordings'][0]['id'])['id']
    assert 'Retained correction.' in lib.detail(restored)['text']
    (lib.folder(restored)/CORRECTIONS).write_text('[]')
    assert lib.detail(restored)['corrections']['error']
    assert 'Retained correction.' not in lib.detail(restored)['text']
