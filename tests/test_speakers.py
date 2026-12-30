# SPDX-License-Identifier: MIT
"""Speaker text is source-aware, tied to the original recording and recoverable."""
import io
import json
from pathlib import Path
import wave

import pytest

from dictate_library import Library, atomic_json
from dictate_speakers import SPEAKERS, build_analysis, overlap_intervals, timed_transcribe, words_from_response


@pytest.fixture
def annotated(tmp_path):
    folder=tmp_path/'2026-12-29 10-00 Voices'
    folder.mkdir()
    with wave.open(str(folder/'piece-0001.wav'),'wb') as audio:
        audio.setnchannels(2);audio.setsampwidth(2);audio.setframerate(16000)
        audio.writeframes(b'\0\0\0\0'*64000)
    original='# Voices\n\nRecorded 2026-12-29 10:00, 0:04 long.\n\n**0:00 You:** My microphone.\n\n**0:01 Others:** Both voices in one paragraph.\n'
    (folder/'transcript.md').write_text(original,encoding='utf-8')
    lib=Library(tmp_path)
    words=[{'text':' First voice.', 'start':1.,'end':1.8},
           {'text':' Other voice.', 'start':2.1,'end':2.8}]
    turns=[{'start':1.,'end':2.,'speaker':'VOICE_B'}, {'start':2.,'end':3.,'speaker':'VOICE_A'}]
    result={'duration':4.,'model':'approved-model','revision':'pinned','segments':turns,'exclusive_segments':turns}
    analysis=build_analysis(folder,lib.pieces(folder)[0],lib.transcript(folder),words,result)
    atomic_json(folder/SPEAKERS,analysis)
    return lib,folder,original


def test_speaker_text_preserves_microphone_original_and_export(annotated):
    lib,folder,original=annotated
    detail=lib.detail(folder.name)
    assert [row['who'] for row in detail['lines']]==['You','Speaker 1','Speaker 2']
    assert detail['lines'][0]['text']=='My microphone.'
    assert [row['start'] for row in detail['lines']]==[0,1,2.1]
    assert 'Speaker 1' in detail['text'] and 'Speaker 2' in detail['text']
    assert (folder/'transcript.md').read_text(encoding='utf-8')==original
    assert detail['speaker_analysis']['status']=='ready'
    assert 'lines' not in lib.listing()['recordings'][0]


def test_changed_transcript_and_audio_fall_back_to_original(annotated):
    lib,folder,original=annotated
    path=folder/'transcript.md'
    path.write_text(original.replace('My microphone.','My edited words.'),encoding='utf-8')
    detail=lib.detail(folder.name)
    assert detail['speaker_analysis']['status']=='stale'
    assert detail['lines'][0]['text']=='My edited words.'
    path.write_text(original,encoding='utf-8')
    wav=folder/'piece-0001.wav'
    wav.write_bytes(wav.read_bytes()+b'changed')
    assert lib.detail(folder.name)['speaker_analysis']['status']=='stale'


@pytest.mark.parametrize('content',['not json','[]','{"schema":1,"source":"computer"}'])
def test_unreadable_annotations_keep_original_conversation(annotated,content):
    lib,folder,_=annotated
    (folder/SPEAKERS).write_text(content,encoding='utf-8')
    detail=lib.detail(folder.name)
    assert detail['speaker_analysis']['status']=='invalid'
    assert [row['who'] for row in detail['lines']]==['You','Others']


def test_saved_speaker_text_survives_audio_expiration_and_restore(annotated):
    lib,folder,_=annotated
    (folder/'piece-0001.wav').unlink()
    assert lib.detail(folder.name)['speaker_analysis']['status']=='ready'
    lib.remove(folder.name)
    deleted=lib.listing(True)['recordings'][0]['id']
    restored=lib.restore(deleted)['id']
    assert lib.detail(restored)['lines'][-1]['who']=='Speaker 2'


def test_subword_tokens_are_combined_before_speaker_assignment():
    response={'segments':[{'words':[{'word':' Hello','start':1.,'end':1.2},
                                   {'word':'world','start':1.2,'end':1.5},
                                   {'word':'.','start':1.5,'end':1.5},
                                   {'word':' Next','start':2.,'end':2.2}]}]}
    words=words_from_response(response,10)
    assert words==[{'text':' Helloworld.','start':11.,'end':11.5}, {'text':' Next','start':12.,'end':12.2}]
    with pytest.raises(ValueError):words_from_response({'segments':[]})


def test_timing_request_is_local_to_this_call_and_secret_is_not_an_argument():
    cfg={'url':'https://whisper.invalid/v1/audio/transcriptions','language':'en','api_key':'test-only-key'}
    def opener(request,timeout):
        assert timeout==120
        assert request.headers['Authorization']=='Bearer test-only-key'
        assert b'verbose_json' in request.data and b'token_timestamps' in request.data
        assert 'test-only-key' not in request.full_url
        return io.BytesIO(b'{"segments":[]}')
    assert timed_transcribe(cfg,b'fixture-only-audio',opener)=={'segments':[]}
    assert 'response_format' not in cfg and 'token_timestamps' not in cfg


def test_speaker_handoff_inside_one_word_is_not_overlap(annotated):
    lib,folder,_=annotated
    turns=[{'start':0.,'end':2.,'speaker':'A'},{'start':2.,'end':4.,'speaker':'B'}]
    result={'duration':4.,'model':'fixture','revision':'fixture','segments':turns,'exclusive_segments':turns}
    analysis=build_analysis(folder,lib.pieces(folder)[0],lib.transcript(folder),
                            [{'text':' Handoff','start':1.8,'end':2.2}],result)
    assert not analysis['lines'][0]['overlap']
    assert analysis['overlap_intervals']==[]


def test_true_overlap_does_not_mark_the_whole_speaker_paragraph(annotated):
    lib,folder,_=annotated
    raw=[{'start':0.,'end':4.,'speaker':'A'},{'start':1.,'end':2.,'speaker':'B'}]
    result={'duration':4.,'model':'fixture','revision':'fixture','segments':raw,
            'exclusive_segments':[{'start':0.,'end':4.,'speaker':'A'}]}
    words=[{'text':' Before','start':.2,'end':.8},{'text':' Together','start':1.2,'end':1.8},
           {'text':' After','start':2.2,'end':2.8}]
    analysis=build_analysis(folder,lib.pieces(folder)[0],lib.transcript(folder),words,result)
    assert [row['overlap'] for row in analysis['lines']]==[False,True,False]
    assert [row['text'] for row in analysis['lines']]==['Before','Together','After']


def test_overlap_requires_distinct_voices_and_handles_nested_turns():
    assert overlap_intervals([{'start':0,'end':2,'speaker':'A'},
                              {'start':1,'end':3,'speaker':'A'}])==[]
    turns=[{'start':0,'end':4,'speaker':'A'}, {'start':.5,'end':3.5,'speaker':'A'},
           {'start':1,'end':2,'speaker':'B'}, {'start':2,'end':3,'speaker':'C'}]
    assert overlap_intervals(turns)==[{'start':1,'end':3}]
