# The Recorder

The Recorder is part of the dictation app on Windows. It records your microphone and the computer's sound, writes down what was said, and keeps both on your PC. [Back to the README](../README.md#the-recorder-windows)

The pictures show made-up recordings. This is the first version, so the windows may look a little different later.

## Make a recording

Tray menu > Start recording. A sound check shows how loud your mic and the computer's sound are, and takes a name and the names and topics that come up (they help spell them). The recording goes to `recordings` in the app's folder, one folder per recording with the audio in pieces of about a minute and `transcript.md`. A window shows the transcript as it comes in, about a minute behind, as You (your mic) and Others (the computer's sound, such as a call). Dictation keeps working while it records: the Recorder's pieces wait while you dictate. If the server drops out, the recording goes on and the transcript catches up when it is back. If it is still away when you stop, the missing parts stay marked: open the recording and use Retry transcription later. Tell everyone that you're recording.

![The sound check before a recording: a name, the microphone, the computer's sound with their levels, and names that come up](images/recorder-sound-check.png)

**Choose what to capture:** The sound check lets you turn off the microphone or computer sound for a voice memo or a stream. Keep at least one source selected. Leaving or closing the Recorder window keeps capture running; use Stop and save to finish. The saved recording view shows when its transcript is still finishing or has missing parts. Retry transcription uses saved audio and keeps a backup before replacing missing transcript segments.

![The live view: the levels of both sides and the transcript so far](images/recorder-live.png)

## Find and open recordings

Click or double-click the Windows tray icon, or choose its Recordings menu item, to open Recent recordings, the full date-grouped recording history. Click a recording card to open its full transcript and audio. The title and arrow also work from the keyboard, the star toggles Keep, and Play controls audio without leaving the list. The mouse Back and Forward buttons, or `Alt+Left` and `Alt+Right`, move between the pages you visited and keep your place in each. Every sidebar destination has an icon; collapsing navigation leaves an icon rail for New recording, Recent recordings, Kept audio, Search, Recently deleted and Settings. Hover for labels, or expand to show them. On narrow windows, expanded navigation overlays the workspace; Escape returns to the rail. Recent uses a history icon and includes starred and unstarred recordings. Kept audio uses a star and includes recordings explicitly protected from automatic cleanup. Search recording names and transcript text with `Ctrl+K`; click outside search, press Escape or use its close button to dismiss it. `Ctrl+F` finds and highlights matches in an open conversation without hiding its context.

![Recent recordings, grouped by day](images/recorder-library.png)

## Listen and read

A docked player stays available while browsing History and Settings. Audio pieces play on one timeline, with a clickable waveform sampled from the saved audio, playback speed, and labeled 15-second skip icons. Click the waveform, a transcript timestamp or transcript text to seek, preserving play/pause state. Transcript text seeks to its segment's timestamp. The waveform also supports Left/Right and Home/End when focused. Hiding the player pauses audio; Show player in the header restores its position and speed. Switching recordings remembers listening positions until the window closes. Outside text fields and buttons, Space plays or pauses and Left/Right seek five seconds. Rename changes the display name without moving the original files. Copy and Export use the saved transcript, including timestamps. Show files opens its folder.

![A saved conversation with its transcript and player](images/recorder-conversation.png)

**Review a short passage:** Drag the waveform beneath its fixed playhead, use the zoom icons for finer movement, and select a range with adjustable start/end handles. Loop repeats that range across saved audio pieces; clearing it restores ordinary playback. While correcting a block, the handles adjust its proposed timing. Elapsed time and total duration appear beneath this single navigation control. These controls select a listening range without trimming or deleting audio.

**Headphones:** Settings > Playback offers Merged (both sources in both ears, the default) or Separated (microphone left, computer sound right). The channel icon beside playback speed switches between them without losing position. This only changes playback; the original stereo recording and transcription stay intact.

## Correct a conversation

Click a speaker name to edit its text, assign an existing or new computer speaker, rename that voice throughout the recording, adjust start/end seconds, or correct its overlap flag. Save with the check button or `Ctrl+Enter`. To split, place the text cursor between words and move the audio playhead to that boundary; Merge next block joins blocks from the same capture source. The conversation toolbar provides Undo/Redo, including after reopening the app. Corrections live in a separate local `.corrections.json` file, take priority over refreshed predictions, and are used by search, Copy and Export. Details > Use latest transcript returns to the current automatic text with Undo available. Original audio and transcript files stay intact. Editing sends no inference requests and does not train the model.

**Saved speaker labels:** Recordings with saved speaker annotations show individual computer voices as Speaker 1, Speaker 2 and so on, with your microphone kept as You. Labels and timing are estimates; uncertain text stays Computer audio. The display, search and transcript export use the saved annotations locally. Original audio and transcript files remain intact, and an edited transcript falls back to its original view until annotations are refreshed. Automatic speaker analysis for new recordings is not enabled yet.

## Storage

Recorder settings starts with automatic audio deletion off. If you enable 30-day or 90-day retention, the app previews affected recordings and asks before applying it. Keep audio exempts a recording, and transcripts survive audio expiration. Delete moves a whole recording to Recently deleted, where Restore brings it back. It stays there for 30 days by default; Settings also offers 7 days, 90 days, or until you delete it yourself. Choosing a shorter period lists any recordings it would remove right away and asks first. Delete now requires a separate confirmation. Cleanup runs while the app is open. These settings affect the Recorder, not hold-to-talk dictation.

## Appearance and Windows

Recorder settings offers Follow Windows, Light and Dark themes, plus Comfortable or Compact history density. These preferences persist across launches.

**Names and icon in Windows:** The tray, Recorder window and taskbar use the same audio icon. Windows runs the app as `WhisperDictation.exe` and the Recorder window as `WhisperRecorder.exe`, with matching file descriptions. Small hosts are compiled locally inside the app's virtual environment using the installed .NET Framework compiler. WebView2 keeps its own browser subprocesses. If named hosts cannot be built, the log explains why and the app falls back to Python.
