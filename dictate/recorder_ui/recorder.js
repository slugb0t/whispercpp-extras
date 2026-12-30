// SPDX-License-Identifier: MIT
// Desktop-only bridge. Audio stays in the local recording library.
(() => {
  'use strict';
  const root = document.getElementById('recorder');
  const screen = document.getElementById('recorder-screen');
  const status = document.getElementById('recorder-status');
  const audio = document.getElementById('recorder-audio');
  const dock = document.getElementById('recorder-player');
  const dialog = document.getElementById('recorder-dialog');
  const searchDialog = document.getElementById('recorder-search-dialog');
  const smallWindow = matchMedia('(max-width:900px)');
  const reducedMotion = matchMedia('(prefers-reduced-motion:reduce)');
  let review=null;
  const state = {
    page: root.dataset.start || 'library', rows: [], deleted: [], errors: [], query: '', find: '',
    findIndex: 0, matches: [], id: null, detail: null, live: null,
    player: null, playerHidden: false, position: 0, speed: 1, piece: -1, url: null, generation: 0,
    loadingAudio: false, seekPlaying: false, route: 0, connected: false, meter: false, poll: false,
    currentError: '', mic: '', system: '', topics: '', title: '', lastList: 0,
    settings: {retention:0, deleted_retention:30, appearance:'system', density:'comfortable', playback:'merged'}, more: false, details: false,
    pieceMode: null,
    follow: true, lastActive: -1, returnPage: 'library', positions: new Map(), scrolls: new Map(),
    waves: new Map(), waveRequests: new Set(), listSignature: '',
    trail: [], at: -1
  };
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const stamp = value => {
    const n = Math.max(0, Math.floor(value || 0));
    return n >= 3600 ? `${Math.floor(n/3600)}:${String(Math.floor(n/60)%60).padStart(2,'0')}:${String(n%60).padStart(2,'0')}` : `${Math.floor(n/60)}:${String(n%60).padStart(2,'0')}`;
  };
  const size = n => n >= 1024*1024 ? (n/1024/1024).toFixed(1)+' MB' : Math.ceil(n/1024)+' KB';
  const button = (text, action, primary=false, disabled=false) => `<button type="button" data-action="${action}" class="${primary?'rr-primary':action==='delete'?'rr-danger':''}" ${disabled?'disabled':''}>${text}</button>`;
  const icon = name => `<svg class="rr-icon" viewBox="0 0 24 24" aria-hidden="true">${{
    new:'<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M12 7v10M7 12h10"/>',
    undo:'<path d="M9 5 4 10l5 5M4 10h9a6 6 0 0 1 0 12"/>',
    redo:'<path d="m15 5 5 5-5 5m5-5h-9a6 6 0 0 0 0 12"/>',
    edit:'<path d="m16 3 5 5-12 12-6 1 1-6zM14 5l5 5"/>',
    check:'<path d="m5 12 4 4L20 5"/>',
    split:'<path d="M12 3v18M4 7l4 5-4 5m16-10-4 5 4 5"/>',
    merge:'<path d="m4 3 8 9 8-9M12 12v9M8 17l4 4 4-4"/>',
    minus:'<path d="M4 12h16"/>',plus:'<path d="M4 12h16M12 4v16"/>',
    loop:'<path d="m18 3 4 4-4 4M22 7H7a4 4 0 0 0-4 4m3 10-4-4 4-4m-4 4h15a4 4 0 0 0 4-4"/>',
    selectRange:'<path d="M7 4H3v16h4M17 4h4v16h-4M8 12h8"/>',
    history:'<path d="M3 11a9 9 0 1 1 2.7 7M3 4v7h7M12 7v5l3 2"/>',
    trash:'<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
    settings:'<path d="m9 3-1 3-3 1-2 4 2 2v4l4 2 3-1 3 1 4-2v-4l2-2-2-4-3-1-1-3z"/><circle cx="12" cy="12" r="3"/>',
    loading:'<circle cx="12" cy="12" r="8" stroke-dasharray="35 16"/>',
    search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    copy:'<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V3H3v13h5"/>',
    export:'<path d="M12 15V3m-4 4 4-4 4 4M4 14v7h16v-7"/>',
    details:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16m3-11h0m0 4h0"/>',
    more:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
    follow:'<path d="m3 4 7 8-7 8m8-16 7 8-7 8M22 4v16"/>',
    close:'<path d="m6 6 12 12M6 18 18 6"/>',
    merged:'<path d="M4 12a8 8 0 0 1 16 0M4 12v6h4v-6zm12 0h4v6h-4zM10 12h4"/>',
    separated:'<path d="M12 3v18M3 9l4 3-4 3m18-6-4 3 4 3M7 12h3m4 0h3"/>',
    play:'<path d="m9 5 10 7-10 7z"/>', pause:'<path d="M8 5v14M16 5v14"/>',
    chevron:'<path d="m8 5 7 7-7 7"/>', keep:'<path d="m12 3 2.8 5.8 6.4.9-4.6 4.5 1.1 6.3-5.7-3-5.7 3 1.1-6.3-4.6-4.5 6.4-.9z"/>',
    rewind:'<path d="M9 5H4V0" transform="translate(0 3)"/><path d="M4 8a9 9 0 1 1-1 8"/><text x="12" y="16" text-anchor="middle" stroke="none" fill="currentColor" font-size="9" font-weight="600">15</text>',
    forward:'<path d="M15 5h5V0" transform="translate(0 3)"/><path d="M20 8a9 9 0 1 0 1 8"/><text x="12" y="16" text-anchor="middle" stroke="none" fill="currentColor" font-size="9" font-weight="600">15</text>'
  }[name] || ''}</svg>`;
  const iconButton=(label,action,name,extra='',disabled=false)=>`<button type="button" class="rr-quiet rr-icon-button" data-action="${action}" aria-label="${esc(label)}" title="${esc(label)}" ${extra} ${disabled?'disabled':''}>${icon(name)}</button>`;
  root.querySelectorAll('[data-nav-icon]').forEach(slot=>{slot.innerHTML=icon(slot.dataset.navIcon);});
  const statusLabel = row => state.live?.id===row.id && state.live.recording ? 'Recording' : ({working:'Finishing transcript',missing:'Transcript has gaps',ready:'Transcript ready','no-transcript':'No transcript yet'}[row.status] || row.status);
  const say = (text, error=false) => {status.textContent=text; status.classList.toggle('rr-error',error); status.setAttribute('role',error?'alert':'status');};
  async function api(action, data={}) {
    if (!window.pywebview?.api?.call) throw Error('The Recorder is not connected. Open Recordings from the tray.');
    const response = await window.pywebview.api.call(action,data);
    if (!response?.ok) throw Error(response?.error || 'The Recorder could not finish this action.');
    return response.value;
  }
  function highlight(text, query) {
    text=String(text ?? ''); if(!query)return esc(text);
    let at=0, html='', found;
    const lower=text.toLowerCase(), needle=query.toLowerCase();
    while((found=lower.indexOf(needle,at))!==-1){html+=esc(text.slice(at,found))+'<mark>'+esc(text.slice(found,found+query.length))+'</mark>';at=found+query.length;}
    return html+esc(text.slice(at));
  }
  function applyPreferences(settings) {
    state.settings={...state.settings,...settings};
    document.documentElement.style.colorScheme=state.settings.appearance==='system'?'light dark':state.settings.appearance;
    root.dataset.density=state.settings.density;
  }
  function rememberPosition() {if(state.player)state.positions.set(state.player.id,state.position);}
  function playing() {return !audio.paused||(state.loadingAudio&&state.seekPlaying);}
  function pausePlayback() {state.generation++;state.loadingAudio=false;state.seekPlaying=false;audio.pause();updatePlayer();}
  function stopAudio(clear=false) {
    rememberPosition(); state.generation++;state.loadingAudio=false;
    audio.pause();audio.removeAttribute('src');audio.load();
    if(state.url)URL.revokeObjectURL(state.url);
    state.url=null;state.piece=-1;state.position=0;state.lastActive=-1;
    if(clear){state.player=null;state.playerHidden=false;dock.hidden=true;dock.innerHTML='';syncPlayerShortcut();}
  }
  function syncPlayerShortcut() {document.getElementById('recorder-player-shortcut').hidden=!state.player||!state.playerHidden;}
  function closeSidebar() {root.classList.remove('sidebar-open');syncSidebar();}
  function syncSidebar() {
    const open=smallWindow.matches?root.classList.contains('sidebar-open'):!root.classList.contains('sidebar-closed');
    const toggle=document.getElementById('sidebar-toggle');
    toggle.setAttribute('aria-expanded',String(open));
    toggle.setAttribute('aria-label',open?'Collapse navigation':'Expand navigation');
    toggle.title=open?'Collapse navigation':'Expand navigation';
    root.classList.toggle('sidebar-collapsed',!open);
    document.getElementById('sidebar-backdrop').hidden=!(smallWindow.matches&&open);
    document.getElementById('recorder-sidebar').inert=false;
  }
  function navigation() {
    root.querySelectorAll('[data-go]').forEach(b=>{
      const selected=b.dataset.go===state.page || (b.dataset.go===state.returnPage && ['detail','check','live'].includes(state.page));
      b.classList.toggle('rr-current',selected);
      if(selected)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');
    });
    const liveButton=document.getElementById('recorder-live-shortcut');
    liveButton.hidden=!state.live||state.live.finished;
    const recording=!!state.live?.recording;
    liveButton.classList.toggle('rr-is-recording',recording);
    if(liveButton.dataset.recording!==String(recording)){
      liveButton.dataset.recording=String(recording);
      liveButton.innerHTML=recording?'<span class="rr-recording-dot" aria-hidden="true"></span><span>Recording · Show</span>':'Finishing transcript · Show';
      liveButton.setAttribute('aria-label',recording?'Recording in progress. Show recording':'Finishing transcript. Show recording');
    }
    const names={library:'Recent recordings',kept:'Kept audio',deleted:'Recently deleted',settings:'Settings',check:'New recording',live:'Recording',detail:'Conversation'};
    document.getElementById('recorder-breadcrumb').textContent=names[state.page]||'Recorder';
    syncSidebar();syncPlayerShortcut();
  }
  async function loadLibrary() {
    const result=await api('list');
    state.rows=result.recordings;state.errors=result.errors;state.lastList=Date.now();
    applyPreferences(result.settings);return result;
  }
  function librarySignature() {return JSON.stringify([state.rows.map(r=>[r.id,r.title,r.status,r.keep,r.seconds,r.bytes]),state.live?.recording,state.live?.id,state.errors]);}
  // Back and forward: the page is loaded from a string, so the window has no address history to use.
  const scrollKey=(page,id)=>page==='detail'?`detail:${id}`:page;
  function remember(page,id) {
    const here=state.trail[state.at];
    if(here&&here.page===page&&here.id===id)return;
    state.trail=state.trail.slice(Math.max(0,state.at-49),state.at+1);
    state.trail.push({page,id});state.at=state.trail.length-1;
  }
  function forget(id) {
    const kept=[];let at=-1;
    state.trail.forEach((entry,index)=>{
      const last=kept[kept.length-1];
      if(entry.id!==id&&!(last&&last.page===entry.page&&last.id===entry.id))kept.push(entry);
      if(index===state.at)at=kept.length-1;
    });
    state.trail=kept;state.at=at;
  }
  async function step(direction) {
    if(dialog.open||searchDialog.open){(dialog.open?dialog:searchDialog).close();return;}
    if(review?.editing()){say('Save or close the correction before leaving this page.',true);return;}
    const entry=state.trail[state.at+direction];if(!entry)return;
    state.at+=direction;await go(entry.page,entry.id,true);
  }
  async function go(page,id=null,stepping=false) {
    review?.navigate();
    const route=++state.route;
    state.scrolls.set(scrollKey(state.page,state.id),screen.scrollTop);
    if(state.page==='check'&&page!=='check'){state.meter=false;await api('meter-stop');}
    if(route!==state.route)return;
    if(['library','kept'].includes(page))state.returnPage=page;
    state.page=page;if(id)state.id=id;
    if(!stepping)remember(page,page==='detail'?state.id:null);
    state.more=false;state.find='';state.findIndex=0;state.currentError='';
    if(smallWindow.matches)closeSidebar();navigation();
    screen.innerHTML='<div class="rr-empty" role="status">Loading…</div>';
    try {
      if(page==='library'||page==='kept') {
        await loadLibrary();if(route!==state.route)return;
        renderHistory();
      } else if(page==='deleted') {
        const result=await api('list',{deleted:true});if(route!==state.route)return;
        state.deleted=result.recordings;renderDeleted(result.errors);
      } else if(page==='detail') {
        const detail=await api('detail',{id:state.id});if(route!==state.route)return;
        state.detail=detail;state.lastActive=-1;
        activate(detail);renderDetail();
      } else if(page==='check') {
        pausePlayback();
        const running=(await api('live')).session;if(route!==state.route)return;
        if(running?.recording){state.live=running;state.trail[state.at]={page:'live',id:null};await go('live',null,true);return;}
        const devices=await api('devices');if(route!==state.route)return;
        renderCheck(devices);await startMeter();
      } else if(page==='live') {
        pausePlayback();state.live=(await api('live')).session;if(route!==state.route)return;renderLive();
      } else if(page==='settings') {
        const settings=await api('settings');if(route!==state.route)return;
        applyPreferences(settings);renderSettings(settings);
      }
      if(route===state.route)screen.scrollTo({top:state.scrolls.get(scrollKey(page,state.id))||0,behavior:'instant'});
    } catch(e) {
      if(route===state.route){screen.innerHTML=`<div class="rr-empty"><h2>Could not open this view</h2><p>${esc(e.message)}</p>${button('Try again','refresh')}${button('History','library')}</div>`;say(e.message,true);}
    }
    navigation();
  }
  function snippet(row, query=state.query.trim()) {
    let text=row.search||row.title;
    if(query){const at=text.toLowerCase().indexOf(query.toLowerCase());if(at>=0){const start=Math.max(0,at-45);return (start?'…':'')+highlight(text.slice(start,start+170),query)+(start+170<text.length?'…':'');}}
    text=text.split('\n').slice(row.search?1:0).filter(line=>line.trim()&&!line.startsWith('# ')&&!line.startsWith('Recorded ')).join(' ').replace(/\*\*[^*]+:\*\*\s*/g,'');
    return esc(text.slice(0,165))+(text.length>165?'…':'');
  }
  function dateGroup(date) {
    const day=String(date).slice(0,10), now=new Date(), yesterday=new Date();yesterday.setDate(now.getDate()-1);
    const iso=d=>`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
    if(day===iso(now))return 'Today';if(day===iso(yesterday))return 'Yesterday';
    const parsed=new Date(day+'T12:00:00');return Number.isNaN(parsed.getTime())?'Earlier':parsed.toLocaleDateString(undefined,{month:'long',day:'numeric',year:'numeric'});
  }
  function renderHistory() {
    screen.innerHTML=`<div class="rr-page-heading"><div><h1>${state.page==='kept'?'Kept audio':'Recent recordings'}</h1><p>${state.page==='kept'?'Star a recording to protect its audio from automatic cleanup. Recent recordings includes starred and unstarred recordings.':'All your recordings. Star one to protect its audio from automatic cleanup.'}</p></div>${button('+ New recording','new',true)}</div><div class="rr-history-tools"><label class="rr-search-box">${icon('search')}<input type="search" id="library-search" aria-label="Search recording names and transcripts" placeholder="Search recordings" value="${esc(state.query)}"></label><span id="history-count" class="rr-small"></span></div><div id="library-errors" class="rr-banner rr-warning" hidden></div><div id="recording-list"></div>`;
    renderRows();state.listSignature=librarySignature();
  }
  function renderRows() {
    const target=document.getElementById('recording-list');if(!target)return;
    const query=state.query.trim().toLowerCase();
    const rows=state.rows.filter(r=>(state.page!=='kept'||r.keep)&&(r.search||r.title).toLowerCase().includes(query));
    const count=document.getElementById('history-count');if(count)count.textContent=`${rows.length} recording${rows.length===1?'':'s'}`;
    const errors=document.getElementById('library-errors');if(errors){errors.textContent=state.errors.join('\n');errors.hidden=!state.errors.length;}
    if(!rows.length){target.innerHTML=`<div class="rr-empty"><h2>${query?'No recordings match':state.page==='kept'?'No kept audio yet':'Your recordings, together'}</h2><p>${query?'Try another title or phrase from a transcript.':state.page==='kept'?'Choose Keep audio on a recording to find it here.':'Record a call, stream or voice memo. Its transcript and audio will be here afterward.'}</p>${query?button('Clear search','clear-search'):button('New recording','new',true)}</div>`;return;}
    let group='';
    target.innerHTML=rows.map(r=>{
      const label=dateGroup(r.date),heading=group!==label?`<div class="rr-group-label">${esc(label)}</div>`:'';group=label;
      const warning=r.status==='missing'||r.partial;
      return heading+`<article class="rr-record" data-record-id="${esc(r.id)}"><div class="rr-record-top"><button type="button" class="rr-quiet rr-icon-button" data-play-id="${esc(r.id)}" aria-label="Play ${esc(r.title)}" ${!r.bytes||r.audio_errors?.length?'disabled':''}>${icon(state.player?.id===r.id&&!audio.paused?'pause':'play')}</button><div class="rr-record-main"><button type="button" class="rr-name" data-open="${esc(r.id)}">${highlight(r.title,state.query)}</button><div class="rr-record-meta"><span>${esc(r.date.slice(11)||r.date)}</span><span>· ${stamp(r.seconds)}</span><span class="rr-badge ${warning?'rr-warning':''} ${state.live?.recording&&state.live.id===r.id?'rr-recording':''}">${esc(statusLabel(r))}</span>${r.keep?'<span>· Kept</span>':''}</div></div><button type="button" class="rr-quiet rr-icon-button" data-keep="${esc(r.id)}" aria-label="${r.keep?'Stop keeping':'Keep'} audio for ${esc(r.title)}" aria-pressed="${r.keep}">${icon('keep')}</button><button type="button" class="rr-quiet rr-icon-button" data-open="${esc(r.id)}" aria-label="Open conversation: ${esc(r.title)}" title="Open conversation">${icon('chevron')}</button></div><p class="rr-record-snippet">${snippet(r)||'Audio saved. Open this recording to review it.'}</p></article>`;
    }).join('');
    updatePlayer();
  }
  function detailBanner(d) {
    if(d.corrections?.error)return d.corrections.error;
    if(d.corrections?.source_changed)return 'The source transcript changed. Your saved corrections are shown.';
    if(['stale','invalid'].includes(d.speaker_analysis?.status)&&!d.corrections?.saved)return 'Saved speaker labels need updating. The original transcript is shown.';
    if(d.retry?.running)return 'Retrying from saved audio. Dictation takes priority.';
    if(d.retry?.error)return 'Retry could not finish: '+d.retry.error;
    if(d.live?.error)return d.live.error+' The audio written before the error is saved.';
    if(d.live?.offline)return 'Server offline. Audio is saved; missing transcript parts will retry.';
    if(d.live&&!d.live.finished)return d.live.recording?'This recording is running. Open Show recording to stop it.':'Finishing the transcript. Completed text and saved audio are available.';
    if(d.partial)return 'An unfinished audio piece was found. Original files are preserved; completed pieces can play here.';
    if(d.audio_errors.length)return 'Some audio is unreadable. The transcript remains available. Show files has the originals.';
    if(d.missing)return 'Some transcript parts are missing. Retry them from saved audio when available.';
    if(!d.pieces.length)return 'Audio is unavailable. Your saved transcript is still here.';
    if(!d.has_transcript)return 'No saved transcript was found. Listen to the audio or retry transcription.';
    return '';
  }
  function renderDetail() {
    const d=state.detail,sources=[...new Set(d.lines.map(l=>l.who).filter(Boolean))].join(' + ');
    const identified=d.speaker_analysis?.status==='ready'||d.corrections?.saved;
    const presentKeys=new Set(d.lines.map(l=>l.speaker_key));
    const voices=(d.speaker_options||[]).filter(s=>s.source==='computer'&&presentKeys.has(s.key)).map(s=>s.label);
    const mic=(d.speaker_options||[]).find(s=>s.source==='microphone')?.label||'You';
    const sourceLegend=identified?[(d.speaker_options||[]).some(s=>s.source==='microphone')?`${esc(mic)} = microphone`:'',voices.length?`${esc(voices.join(', '))} = computer voices`:'','Your saved corrections take priority.'].filter(Boolean).join('<br>'):'You = microphone<br>Others = computer sound<br>Inputs, not identified speakers.';
    screen.innerHTML=`<header class="rr-conversation-header"><div class="rr-row rr-between">${button('‹ Recent recordings','history','',false)}<span class="rr-small">${esc(d.date)}</span></div><h1 id="detail-title">${esc(d.title)}</h1><div class="rr-record-meta"><span>${stamp(d.seconds)}</span>${sources?`<span>· ${esc(sources)}</span>`:''}<span>· Saved on this PC</span></div>${identified?`<p class="rr-small rr-speaker-note">${d.corrections?.saved?'Your saved corrections are shown. Click a speaker name to edit.':'Computer voices are labeled separately. Speaker labels and timing are estimates.'}</p>`:''}<div class="rr-conversation-actions">${iconButton('Copy transcript','copy','copy','',!d.has_transcript)}${iconButton('Export transcript','export','export','',!d.has_transcript)}${iconButton('Recording details','details','details',`aria-expanded="${state.details}"`)}${iconButton('More actions','more','more',`aria-expanded="${state.more}"`)}${review?.tools(d)||''}</div><div class="rr-menu" id="conversation-menu" ${state.more?'':'hidden'}>${button('Rename','rename')}${button('Show files','files')}${(d.missing||!d.has_transcript)&&d.pieces.length?button('Retry transcription','retry',false,d.busy):''}${d.live&&!d.live.finished?button('Show recording','live'):''}${button('Delete recording','delete',false,d.busy)}</div></header><div id="detail-banner" class="rr-banner rr-warning" ${detailBanner(d)?'':'hidden'}>${esc(detailBanner(d))}</div><div class="rr-conversation-grid ${state.details?'rr-with-details':''}"><section class="rr-transcript" aria-label="Transcript"><div class="rr-transcript-tools"><h2>Transcript</h2><div class="rr-row">${iconButton('Find in transcript (Ctrl F)','find','search')}${iconButton('Follow playback','follow','follow',`aria-pressed="${state.follow}"`)}</div></div><div class="rr-find" id="transcript-find" ${state.find?'':'hidden'}><input type="search" id="transcript-search" aria-label="Find in this transcript" placeholder="Find in this transcript" value="${esc(state.find)}"><span class="rr-find-count" id="find-count" aria-live="polite"></span><button type="button" data-action="find-prev" aria-label="Previous match">↑</button><button type="button" data-action="find-next" aria-label="Next match">↓</button><button type="button" data-action="find-close" aria-label="Close transcript find">×</button></div><div id="correction-panel" class="rr-correction-panel" hidden></div><div id="transcript-lines"></div></section><aside class="rr-details" id="conversation-details" aria-label="Recording details" ${state.details?'':'hidden'}><div class="rr-row rr-between"><h2>Details</h2>${iconButton('Close details','details','close')}</div><div><h3>Audio sources</h3><p>${sourceLegend}</p></div><div><h3>Saved audio</h3><p>${size(d.bytes)} · ${d.pieces.length} pieces<br>${d.keep?'Kept until you delete it':'Follows your audio retention setting'}</p></div><button type="button" data-keep="${esc(d.id)}" aria-pressed="${d.keep}">${d.keep?'Kept':'Keep audio'}</button>${button('Show files','files')}${d.corrections?.saved?button('Use latest transcript','correction-latest'):''}<p>Transcript timestamps identify audio segments. Deleted recordings remain restorable for 30 days.</p></aside></div>`;
    renderLines();review?.renderPanel();updatePlayer();
  }
  function renderLines() {
    const target=document.getElementById('transcript-lines');if(!target||!state.detail)return;
    const d=state.detail;state.matches=[];
    const mark=(text,lineIndex)=>{
      if(!state.find)return esc(text);
      let html='',at=0,found;const lower=text.toLowerCase(),needle=state.find.toLowerCase();
      while((found=lower.indexOf(needle,at))!==-1){const index=state.matches.length;state.matches.push({lineIndex,offset:found});html+=esc(text.slice(at,found))+`<mark id="transcript-match-${index}" data-match="${index}">${esc(text.slice(found,found+state.find.length))}</mark>`;at=found+state.find.length;}
      return html+esc(text.slice(at));
    };
    if(!d.lines.length)target.innerHTML=d.has_transcript?`<p class="rr-plain">${mark(d.text,-1)}</p>`:'<p class="rr-small">No transcript has been saved yet.</p>';
    else target.innerHTML=d.lines.map((line,index)=>`<div class="rr-line" data-line="${index}" data-time="${line.start}"><button type="button" data-seek="${line.start}" ${!d.pieces.length||d.audio_errors.length?'disabled':''} aria-label="Jump to ${esc(line.time)}">${esc(line.time)}</button><div><div class="rr-speaker"><span class="rr-source-dot ${line.speaker_index?'rr-speaker-'+((line.speaker_index-1)%3+1):line.source==='computer'?'rr-unassigned':line.who==='Others'?'rr-others':''}"></span>${review?.speaker(line,d)||esc(line.who||'Audio')}${line.overlap?'<span class="rr-badge rr-warning" title="Contains overlapping voices">Overlap</span>':''}</div><p class="rr-seek-text ${line.state==='done'?'':'rr-small'}" ${d.pieces.length&&!d.audio_errors.length?`data-transcript-seek="${line.start}" role="button" tabindex="0" aria-label="Seek audio to ${esc(line.time)}" title="Click to seek to ${esc(line.time)}"`:''}>${mark(line.text,index)}</p></div></div>`).join('');
    state.findIndex=Math.min(state.findIndex,Math.max(0,state.matches.length-1));paintFind();updatePlayer();
  }
  function paintFind(scroll=false) {
    screen.querySelectorAll('[data-match]').forEach(mark=>mark.classList.toggle('rr-current-match',Number(mark.dataset.match)===state.findIndex));
    const count=document.getElementById('find-count');if(count)count.textContent=state.find?state.matches.length?`${state.findIndex+1} of ${state.matches.length}`:'No matches':'';
    screen.querySelectorAll('[data-action="find-prev"],[data-action="find-next"]').forEach(b=>b.disabled=!state.matches.length);
    if(scroll)document.getElementById('transcript-match-'+state.findIndex)?.scrollIntoView({block:'nearest',behavior:reducedMotion.matches?'instant':'smooth'});
  }
  function activate(d) {
    if(state.player?.id!==d.id){stopAudio();state.position=state.positions.get(d.id)||0;state.follow=true;}
    state.player=d;
    const duration=d.pieces.reduce((n,p)=>n+p.seconds,0);state.position=Math.min(state.position,duration);
    renderPlayer();loadWaveform(d);
  }
  function waveSignature(d) {return d.pieces.map(p=>p.name+':'+p.bytes).join('|');}
  async function loadWaveform(d) {
    const signature=waveSignature(d),cached=state.waves.get(d.id),key=d.id+'|'+signature;
    if(cached?.signature===signature||state.waveRequests.has(key))return;
    state.waveRequests.add(key);
    try {
      const result=await api('waveform',{id:d.id,points:2048});state.waves.set(d.id,{signature,peaks:result.peaks});
      root.querySelectorAll('[data-wave-slot]').forEach(slot=>{if(slot.dataset.waveSlot===d.id)slot.innerHTML=waveformHTML(d);});
      updatePlayer();
    } catch { /* Playback remains available if a waveform cannot be sampled. */ }
    finally {state.waveRequests.delete(key);}
  }
  function waveformHTML(d) {
    const rawPeaks=state.waves.get(d.id)?.peaks;
    const peaks=rawPeaks?.length>160?Array.from({length:160},(_,i)=>rawPeaks[Math.floor(i*rawPeaks.length/160)]):rawPeaks;
    if(!peaks?.length)return '<div class="rr-waveform-empty">'+(d.pieces.length?'Audio overview':'No saved audio')+'</div>';
    const duration=d.pieces.reduce((n,p)=>n+p.seconds,0),playable=duration>0&&!d.audio_errors.length;
    return `<div class="rr-waveform" data-wave-id="${esc(d.id)}" role="slider" tabindex="${playable?'0':'-1'}" aria-disabled="${!playable}" aria-label="Seek through saved audio" aria-valuemin="0" aria-valuemax="${duration}" aria-valuenow="0" aria-valuetext="0:00 of ${stamp(duration)}" title="Click to seek. Left and Right move 5 seconds.">${peaks.map(peak=>`<span aria-hidden="true" style="height:${2+Math.sqrt(Math.min(1,Math.max(0,peak)))*27}px"></span>`).join('')}</div>`;
  }
  function renderPlayer() {
    const d=state.player;if(!d){dock.hidden=true;return;}
    const playable=!!d.pieces.length&&!d.audio_errors.length;state.playerHidden=false;dock.hidden=false;syncPlayerShortcut();
    dock.innerHTML=`<div class="rr-player-heading"><button type="button" class="rr-quiet rr-player-title" data-open="${esc(d.id)}">${esc(d.title)}</button><div class="rr-transport"><button type="button" class="rr-primary rr-icon-button" data-action="play" aria-label="Play" title="Play" ${playable?'':'disabled'}>${icon('play')}</button><button type="button" class="rr-icon-button" data-action="rewind" aria-label="Rewind 15 seconds" title="Rewind 15 seconds" ${playable?'':'disabled'}>${icon('rewind')}</button><button type="button" class="rr-icon-button" data-action="forward" aria-label="Forward 15 seconds" title="Forward 15 seconds" ${playable?'':'disabled'}>${icon('forward')}</button><select id="playback-speed" aria-label="Playback speed"><option value="1">1×</option><option value="1.25">1.25×</option><option value="1.5">1.5×</option><option value="2">2×</option></select>${iconButton(state.settings.playback==='merged'?'Merged playback. Switch to separated channels.':'Separated playback. Switch to merged audio.','toggle-playback',state.settings.playback==='merged'?'merged':'separated',`aria-pressed="${state.settings.playback==='merged'}"`)}${iconButton('Hide player. Reopen with Show player in the header.','close-player','close')}</div></div>${review?.playerHTML(d)||''}`;
    document.getElementById('playback-speed').value=String(state.speed);updatePlayer();
  }
  function updatePlayer() {
    review?.update();
    const d=state.player;if(!d)return;
    const play=dock.querySelector('[data-action="play"]');if(play){const label=state.loadingAudio?'Loading audio':audio.paused?'Play':'Pause';play.innerHTML=icon(state.loadingAudio?'loading':audio.paused?'play':'pause');play.setAttribute('aria-label',label);play.title=label;play.setAttribute('aria-busy',String(state.loadingAudio));}
    root.querySelectorAll('[data-play-id]').forEach(b=>{const playing=b.dataset.playId===d.id&&!audio.paused;b.innerHTML=icon(playing?'pause':'play');b.setAttribute('aria-label',(playing?'Pause ':'Play ')+(state.rows.find(r=>r.id===b.dataset.playId)?.title||'recording'));});
    const duration=d.pieces.reduce((n,p)=>n+p.seconds,0);
    root.querySelectorAll('[data-wave-id]').forEach(wave=>{
      const position=wave.dataset.waveId===d.id?state.position:0;
      wave.setAttribute('aria-valuenow',String(position));wave.setAttribute('aria-valuetext',`${stamp(position)} of ${stamp(Number(wave.getAttribute('aria-valuemax')))}`);
      wave.querySelectorAll('span').forEach((bar,i,bars)=>bar.classList.toggle('rr-played',wave.dataset.waveId===d.id&&i/bars.length<(duration?position/duration:0)));
    });
    if(state.page==='detail'&&state.detail?.id===d.id){
      let active=-1;d.lines.forEach((line,i)=>{if(line.start<=state.position)active=i;});
      screen.querySelectorAll('[data-line]').forEach(line=>line.classList.toggle('rr-active',Number(line.dataset.line)===active));
      if(active!==state.lastActive&&state.follow&&!audio.paused&&!state.find)screen.querySelector(`[data-line="${active}"]`)?.scrollIntoView({block:'nearest',behavior:reducedMotion.matches?'instant':'smooth'});
      state.lastActive=active;
    }
  }
  async function seek(position,play=false) {
    review?.allowSeek(position);
    const d=state.player;if(!d?.pieces.length||d.audio_errors.length)return;
    state.seekPlaying=play;
    if(state.playerHidden)renderPlayer();
    const duration=d.pieces.reduce((n,p)=>n+p.seconds,0);position=Math.max(0,Math.min(position,Math.max(0,duration-.001)));
    const index=d.pieces.findIndex(p=>position>=p.start&&position<p.start+p.seconds);if(index<0)return;
    const generation=++state.generation;
    if(index===state.piece&&state.pieceMode===state.settings.playback&&audio.readyState>=1){state.loadingAudio=false;audio.currentTime=Math.max(0,position-d.pieces[index].start);state.position=position;updatePlayer();if(play)await audio.play();return;}
    state.loadingAudio=true;audio.pause();updatePlayer();
    try {
      const mode=state.settings.playback;
      const result=await api('audio',{id:d.id,name:d.pieces[index].name,mode});if(generation!==state.generation)return;
      const bytes=Uint8Array.from(atob(result.audio),c=>c.charCodeAt(0)),oldURL=state.url;
      state.url=URL.createObjectURL(new Blob([bytes],{type:'audio/wav'}));state.piece=index;state.pieceMode=mode;
      await new Promise((resolve,reject)=>{
        let timer;const clean=()=>{clearTimeout(timer);audio.removeEventListener('loadedmetadata',loaded);audio.removeEventListener('error',failed);};
        const loaded=()=>{clean();resolve();},failed=()=>{clean();reject(Error('This audio piece could not be played. Use Show files to inspect it.'));};
        audio.addEventListener('loadedmetadata',loaded);audio.addEventListener('error',failed);timer=setTimeout(failed,10000);audio.src=state.url;audio.load();if(oldURL)URL.revokeObjectURL(oldURL);
      });
      if(generation!==state.generation)return;
      audio.playbackRate=state.speed;audio.currentTime=Math.max(0,position-d.pieces[index].start);state.position=position;if(play)await audio.play();
    } catch(e){if(generation===state.generation)throw e;}
    finally {if(generation===state.generation){state.loadingAudio=false;updatePlayer();}}
  }
  audio.addEventListener('timeupdate',()=>{if(review?.isDragging())return;if(state.player&&state.piece>=0&&state.player.pieces[state.piece]){state.position=state.player.pieces[state.piece].start+audio.currentTime;rememberPosition();if(review?.loopBoundary())return;updatePlayer();}});
  audio.addEventListener('play',updatePlayer);audio.addEventListener('pause',updatePlayer);
  audio.addEventListener('ended',()=>{if(review?.loopBoundary(true))return;const next=state.player?.pieces[state.piece+1];if(next)seek(next.start,true).catch(e=>say(e.message,true));else updatePlayer();});

  async function seekWave(wave,position) {
    if(wave.getAttribute('aria-disabled')==='true')return;
    const resume=playing(),id=wave.dataset.waveId;
    if(state.player?.id!==id)activate(await api('detail',{id}));
    await seek(position,resume);
  }
  async function setPlayback(mode) {
    const resume=playing(),position=state.position;
    applyPreferences(await api('playback-save',{mode}));
    if(state.player&&!state.playerHidden){renderPlayer();await seek(position,resume);}
    say(mode==='merged'?'Merged playback: both sources in both ears.':'Separated playback: microphone left, computer sound right.');
  }

  function renderCheck(devices) {
    const options=(names,defaultName,label)=>`<option value="">Windows default${defaultName?' ('+esc(defaultName)+')':''}</option>${names.map(n=>`<option value="${esc(n)}">${esc(n)}</option>`).join('')}<option value="__none__">No ${label}</option>`;
    screen.innerHTML=`<div class="rr-form rr-stack"><div class="rr-row rr-between"><h1>New recording</h1>${button('Cancel','library')}</div><p class="rr-small">Check what you want to capture before you start.</p><label class="rr-field">Recording name<input id="recording-title" maxlength="120" placeholder="Untitled recording" value="${esc(state.title)}"></label><div class="rr-fields"><label class="rr-field">Microphone<select id="recording-mic">${options(devices.mics,devices.mic,'microphone')}</select><div class="rr-meter" role="meter" aria-label="Microphone level" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span id="mic-level" style="width:0"></span></div><span class="rr-small" id="mic-note">You</span></label><label class="rr-field">Computer sound<select id="recording-system">${options(devices.outputs,devices.output,'computer sound')}</select><div class="rr-meter" role="meter" aria-label="Computer sound level" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span id="system-level" style="width:0"></span></div><span class="rr-small" id="system-note">Others</span></label></div><div id="meter-errors" class="rr-banner rr-warning" role="alert" hidden></div><label class="rr-field">Names and topics <span class="rr-small">Optional. Helps spell names and specialist terms.</span><textarea id="recording-topics" rows="3" maxlength="4000">${esc(state.topics)}</textarea></label><div class="rr-banner">Use a headset to help keep the two audio sources separate. Let people know you’re recording.</div><div class="rr-row rr-between"><span class="rr-small">Audio and transcript save on this PC.</span>${button('Start recording','start',true)}</div></div>`;
    document.getElementById('recording-mic').value=devices.mic_selected || '';
    document.getElementById('recording-system').value=devices.system_selected || '';
  }
  async function startMeter() {
    const mic=document.getElementById('recording-mic'),system=document.getElementById('recording-system');if(!mic||!system)return;
    state.mic=mic.value;state.system=system.value;
    const route=state.route;
    const result=await api('meter-start',{mic:mic.value,system:system.value});
    if(route!==state.route){await api('meter-stop');return;}
    state.meter=true;updateMeters(result);
  }
  function updateMeters(result) {
    for(const label of ['mic','system']) {
      const level=document.getElementById(label+'-level');if(!level)continue;
      const rms=result.levels[label],value=rms?Math.min(100,Math.max(0,(20*Math.log10(Math.max(1,rms)/32768)+60)/60*100)):0;
      level.style.width=value+'%';level.parentElement.setAttribute('aria-valuenow',Math.round(value));
      document.getElementById(label+'-note').textContent=result.errors[label]?'Cannot open this source':rms===null||rms===undefined?'Not recording this source':rms<100?'Quiet right now':'Sound detected';
    }
    const errors=document.getElementById('meter-errors');if(errors){errors.textContent=Object.values(result.errors).join('; ');errors.hidden=!errors.textContent;}
  }
  function renderLive() {
    const live=state.live;
    if(!live){screen.innerHTML=`<div class="rr-empty"><h1>No recording in progress</h1>${button('New recording','new',true)}${button('All recordings','library')}</div>`;return;}
    const message=live.error?live.error:live.offline?'Server offline. Audio keeps recording; transcription will retry.':live.recording?'Audio is saving on this PC. Transcript segments usually arrive about a minute behind.':live.finished?'Recording saved.':`Finishing transcript: ${live.waiting} part${live.waiting===1?'':'s'} left.`;
    screen.innerHTML=`<div class="rr-stack"><div class="rr-row rr-between"><div><h1>${esc(live.title)}</h1><div class="rr-row" style="margin-top:8px"><span>${live.recording?'<span class="rr-dot"></span>Recording':live.finished?'Saved':'Finishing transcript'}</span><span class="rr-live-time">${stamp(live.seconds)}</span></div></div>${live.recording?button('Stop and save','stop'):button('Open saved recording','saved',true)}</div><div class="rr-banner ${live.error||live.offline?'rr-warning':''}">${esc(message)}</div><div class="rr-fields">${['mic','system'].map(k=>`<div><span class="rr-small">${k==='mic'?'You':'Others'} · ${esc(live[k]?.device||'Not recording this source')}</span><div class="rr-meter"><span data-live-meter="${k}" style="width:${live[k]?.live?Math.min(100,Math.max(0,(20*Math.log10(Math.max(1,live[k].live)/32768)+60)/60*100)):0}%"></span></div></div>`).join('')}</div>${live.problems.length?`<div class="rr-banner rr-warning">${live.problems.map(esc).join('<br>')}</div>`:''}<div class="rr-row rr-between"><h2>Live transcript</h2>${button('Return to library','library')}</div><p class="rr-small">Leaving or closing this window keeps the recording running. Use Stop and save to finish it.</p><div>${live.lines.length?live.lines.map(l=>`<div class="rr-line"><span class="rr-small">${esc(l.time)}</span><div><div class="rr-speaker">${esc(l.who||'Audio')}</div><p class="${l.state==='done'?'':'rr-small'}">${esc(l.text)}</p></div></div>`).join(''):'<p class="rr-small">The first transcript segment appears after an audio piece is saved. Dictation takes priority.</p>'}</div></div>`;
  }

  function deletedPeriod() {const days=state.settings.deleted_retention;return days?`for ${days} days`:'until you delete them permanently';}
  function daysLeft(row) {
    const days=state.settings.deleted_retention;if(!days)return '';
    const left=Math.max(0,days-Math.floor((Date.now()/1000-row.deleted_at)/86400));return `${left} day${left===1?'':'s'} left · `;
  }
  function renderDeleted(errors=[]) {
    screen.innerHTML=`<div class="rr-page-heading"><div><h1>Recently deleted</h1><p>Deleted recordings stay here ${deletedPeriod()}. You can change this in Settings.</p></div></div>${errors.length?`<div class="rr-banner rr-warning">${errors.map(esc).join('<br>')}</div>`:''}${state.deleted.length?state.deleted.sort((a,b)=>b.deleted_at-a.deleted_at).map(r=>`<article class="rr-record"><div class="rr-record-top"><div class="rr-record-main"><h2>${esc(r.title)}</h2><p class="rr-small">${daysLeft(r)}${size(r.bytes)}</p></div><button type="button" data-restore="${esc(r.id)}">Restore</button><button type="button" class="rr-danger" data-purge="${esc(r.id)}">Delete now</button></div></article>`).join(''):'<div class="rr-empty"><h2>No deleted recordings</h2><p>Recordings you delete appear here first, so you can restore them.</p></div>'}`;
  }
  function renderSettings(settings) {
    screen.innerHTML=`<div class="rr-form rr-stack"><div><h1>Settings</h1><p class="rr-small" style="margin-top:8px">Appearance, recording and storage.</p></div><section class="rr-section rr-stack"><h2>Appearance</h2><div class="rr-fields"><label class="rr-field">Theme<select id="appearance"><option value="system">Follow Windows</option><option value="light">Light</option><option value="dark">Dark</option></select></label><label class="rr-field">History density<select id="history-density"><option value="comfortable">Comfortable</option><option value="compact">Compact</option></select></label></div>${button('Save appearance','save-preferences',true)}</section><section class="rr-section rr-stack"><h2>Playback</h2><label class="rr-field">Channel layout<select id="playback-mode"><option value="merged">Merged: both sources in both ears</option><option value="separated">Separated: microphone left, computer right</option></select></label><p class="rr-small">Changes how saved recordings play. Original audio and transcription stay unchanged. You can also switch using the channel icon beside playback speed.</p></section><section class="rr-section rr-stack"><h2>Audio storage</h2><label class="rr-field">Automatically remove saved audio<select id="retention"><option value="0">Never</option><option value="30">After 30 days</option><option value="90">After 90 days</option></select></label><p class="rr-small">Kept recordings are exempt. Transcripts stay. You’ll review affected recordings before enabling cleanup.</p>${button('Save storage preference','save-settings')}</section><section class="rr-section rr-stack"><h2>Recently deleted</h2><label class="rr-field">Keep deleted recordings<select id="deleted-retention"><option value="7">For 7 days</option><option value="30">For 30 days</option><option value="90">For 90 days</option><option value="0">Until I delete them</option></select></label><p class="rr-small">You can restore a recording during this time. After that its audio and transcript are removed permanently while the app is running.</p><div class="rr-row">${button('Save deletion preference','save-deleted')}${button('View Recently deleted','deleted')}</div></section><section class="rr-section rr-stack"><h2>Transcription and capture</h2><p class="rr-small">Uses your existing Whisper server. Dictation takes priority. Offline audio is saved and missing transcript segments are marked. Check your selected sources before recording.</p>${button('Open sound check','new')}${button('Open recordings folder','root-files')}</section><section class="rr-section rr-stack"><h2>Keyboard shortcuts</h2><p class="rr-small">Ctrl K: search recordings<br>Ctrl F: find in the current view<br>Space: play or pause, outside text fields and buttons<br>Left / Right: seek 5 seconds, outside text fields and buttons<br>Alt Left / Alt Right, or the mouse Back and Forward buttons: previous or next page</p></section></div>`;
    document.getElementById('retention').value=String(settings.retention);
    document.getElementById('deleted-retention').value=String(settings.deleted_retention);
    document.getElementById('appearance').value=settings.appearance||'system';
    document.getElementById('history-density').value=settings.density||'comfortable';
    document.getElementById('playback-mode').value=settings.playback||'merged';
  }
  function confirm(title,body,accept='Confirm',danger=false,input=null) {
    return new Promise(resolve=>{
      dialog.innerHTML=`<form method="dialog" class="rr-stack"><h2>${esc(title)}</h2><div class="rr-dialog-body">${body}</div>${input!==null?`<label class="rr-field">Recording name<input id="dialog-input" maxlength="120" value="${esc(input)}" required></label>`:''}<div class="rr-row rr-between"><button value="cancel" formnovalidate>Cancel</button><button value="accept" class="${danger?'rr-danger':'rr-primary'}">${esc(accept)}</button></div></form>`;
      dialog.returnValue='';dialog.addEventListener('close',()=>resolve(dialog.returnValue==='accept'?(input===null?true:document.getElementById('dialog-input').value.trim()):false),{once:true});dialog.showModal();
    });
  }
  function searchResults() {
    const query=document.getElementById('global-search').value.trim(),needle=query.toLowerCase();
    const rows=state.rows.filter(r=>(r.search||r.title).toLowerCase().includes(needle)).slice(0,30);
    document.getElementById('search-results').innerHTML=rows.length?rows.map(r=>`<button type="button" data-search-open="${esc(r.id)}"><strong>${highlight(r.title,query)}</strong><span class="rr-small">${esc(r.date)} · ${stamp(r.seconds)} · ${esc(statusLabel(r))}</span>${query?`<span class="rr-small">${snippet(r,query)}</span>`:''}</button>`).join(''):'<p class="rr-small">No recordings match. Try another title or phrase.</p>';
    document.getElementById('search-count').textContent=query?`${rows.length}${rows.length===30?'+':''} results`:'Recent recordings';
  }
  async function openSearch() {
    if(dialog.open)return;
    if(!state.rows.length)await loadLibrary();
    if(!searchDialog.open)searchDialog.showModal();
    const input=document.getElementById('global-search');input.value='';searchResults();input.focus();
  }
  async function refreshSelected(id) {
    const d=await api('detail',{id});
    if(state.player?.id===id){state.player=d;renderPlayer();loadWaveform(d);}
    if(state.page==='detail'&&state.id===id){state.detail=d;renderDetail();}
    await loadLibrary();
    if(['library','kept'].includes(state.page))renderRows();
    return d;
  }
  async function perform(target) {
    const reviewed=review?.action(target);if(reviewed!==false&&reviewed!==undefined){await reviewed;return;}
    const action=target.dataset.action;
    if(target.dataset.searchOpen){searchDialog.close();await go('detail',target.dataset.searchOpen);return;}
    if(target.dataset.go){await go(target.dataset.go);return;}
    if(target.dataset.open){await go('detail',target.dataset.open);return;}
    if(target.dataset.playId){const id=target.dataset.playId;if(state.player?.id===id&&!audio.paused){audio.pause();return;}if(state.player?.id!==id)activate(await api('detail',{id}));await seek(state.position,true);return;}
    if(target.dataset.keep){const id=target.dataset.keep,row=state.rows.find(r=>r.id===id)||state.detail;await api('keep',{id,keep:!row.keep});await refreshSelected(id);say(row.keep?'Audio now follows your storage setting.':'Audio marked to keep.');return;}
    if(target.dataset.restore){await api('restore',{id:target.dataset.restore});await loadLibrary();await go('deleted');say('Recording restored to History.');return;}
    if(target.dataset.purge){if(await confirm('Delete this recording permanently?','Its transcript and audio will be removed. This cannot be undone.','Delete permanently',true)){await api('purge',{id:target.dataset.purge,confirm:true});await go('deleted');say('Recording permanently deleted.');}return;}
    if(target.dataset.seek!==undefined){await seek(Number(target.dataset.seek),playing());return;}
    if(action==='sidebar'){if(smallWindow.matches)root.classList.toggle('sidebar-open');else root.classList.toggle('sidebar-closed');syncSidebar();return;}
    if(action==='search'){await openSearch();return;}
    if(action==='search-close'){searchDialog.close();return;}
    if(['library','deleted','live'].includes(action)){await go(action);return;}
    if(action==='history'){await go(state.returnPage);return;}
    if(action==='clear-search'){state.query='';document.getElementById('library-search').value='';renderRows();return;}
    if(action==='refresh'){await go(state.page,state.id);return;}
    if(action==='new'){await go('check');return;}
    if(action==='saved'){await go('detail',state.live.id);return;}
    if(action==='close-player'){pausePlayback();state.playerHidden=true;dock.hidden=true;syncPlayerShortcut();document.getElementById('recorder-player-shortcut').focus();say('Player hidden. Use Show player to reopen it.');return;}
    if(action==='show-player'){renderPlayer();dock.querySelector('[data-action="play"]')?.focus();return;}
    if(action==='toggle-playback'){await setPlayback(state.settings.playback==='merged'?'separated':'merged');return;}
    if(action==='play'){if(playing()){pausePlayback();return;}if(!state.player)return;const total=state.player.pieces.reduce((n,p)=>n+p.seconds,0);await seek(state.position>=total-.05?0:state.position,true);return;}
    if(action==='rewind'||action==='forward'){await seek(state.position+(action==='rewind'?-15:15),playing());return;}
    if(action==='details'){state.details=!state.details;renderDetail();return;}
    if(action==='more'){state.more=!state.more;const menu=document.getElementById('conversation-menu');menu.hidden=!state.more;target.setAttribute('aria-expanded',String(state.more));return;}
    if(action==='find'){document.getElementById('transcript-find').hidden=false;document.getElementById('transcript-search').focus();return;}
    if(action==='find-close'){state.find='';state.findIndex=0;document.getElementById('transcript-search').value='';document.getElementById('transcript-find').hidden=true;renderLines();screen.querySelector('[data-action="find"]').focus();return;}
    if(action==='find-prev'||action==='find-next'){if(state.matches.length){state.findIndex=(state.findIndex+(action==='find-prev'?-1:1)+state.matches.length)%state.matches.length;paintFind(true);}return;}
    if(action==='follow'){state.follow=!state.follow;target.setAttribute('aria-pressed',String(state.follow));state.lastActive=-1;updatePlayer();return;}
    const record=state.page==='detail'?state.detail:null,id=record?.id;
    if(action==='rename'){const title=await confirm('Rename recording','The original audio and transcript files stay in place.','Save name',false,record.title);if(title){await api('rename',{id,title});await refreshSelected(id);say('Recording renamed.');}return;}
    if(action==='copy'||action==='export'){const result=await api(action,{id});say(result.cancelled?'Export cancelled.':action==='copy'?'Transcript copied.':'Transcript exported.');return;}
    if(action==='files'||action==='root-files'){await api('files',action==='files'?{id}:{});say('Opened the recordings folder.');return;}
    if(action==='delete'){if(await confirm('Move to Recently deleted?',`<strong>${esc(record.title)}</strong> and its audio stay restorable ${deletedPeriod()}.`,'Move recording',true)){if(state.player?.id===id)stopAudio(true);await api('delete',{id});forget(id);await go('library');say('Recording moved to Recently deleted.');}return;}
    if(action==='retry'){await api('retry',{id});await refreshSelected(id);say('Retry started. Dictation takes priority.');return;}
    if(action==='start'){
      const mic=document.getElementById('recording-mic').value,system=document.getElementById('recording-system').value;
      if(mic===system&&mic==='__none__')throw Error('Choose at least one audio source.');
      state.title=document.getElementById('recording-title').value.trim();state.topics=document.getElementById('recording-topics').value;state.meter=false;
      try{const result=await api('start',{mic,system,title:state.title,topics:state.topics});state.id=result.id;state.title='';await go('live');say('Recording started.');}
      catch(e){if(state.page==='check')await startMeter().catch(()=>{});throw e;}return;
    }
    if(action==='stop'){const result=await api('stop',{id:state.live.id});state.live={...state.live,recording:false};navigation();await loadLibrary();await go('detail',result.id);say('Audio saved. Any remaining transcript parts are finishing.');return;}
    if(action==='save-preferences'){const preferences=await api('preferences-save',{appearance:document.getElementById('appearance').value,density:document.getElementById('history-density').value});applyPreferences(preferences);say('Appearance saved.');return;}
    if(action==='save-deleted'){
      const days=Number(document.getElementById('deleted-retention').value),preview=await api('deleted-preview',{days}),count=preview.affected.length;
      const accepted=!count||await confirm('Delete older recordings permanently?',`<p>${count} recording${count===1?' was':'s were'} deleted more than ${days} days ago (${size(preview.bytes)}). Saving this removes ${count===1?'its':'their'} audio and transcripts now. This cannot be undone.</p><ul>${preview.affected.map(r=>'<li>'+esc(r.title)+'</li>').join('')}</ul>`,'Save and delete',true);
      if(accepted){const result=await api('deleted-save',{days,confirm:true,affected:preview.affected.map(r=>r.id)});applyPreferences(result);renderSettings(result);say('Deletion preference saved.');}return;
    }
    if(action==='save-settings'){
      const days=Number(document.getElementById('retention').value),preview=await api('retention-preview',{days});
      const accepted=!days||await confirm('Enable automatic audio cleanup?',`<p>${preview.affected.length} recording${preview.affected.length===1?'':'s'} (${size(preview.bytes)}) would lose audio now. Transcripts and kept recordings stay.</p>${preview.affected.length?'<ul>'+preview.affected.map(r=>'<li>'+esc(r.title)+'</li>').join('')+'</ul>':''}<p>Other unkept audio will expire after ${days} days. This removes audio permanently.</p>`,'Enable cleanup',true);
      if(accepted){const result=await api('settings-save',{days,confirm:true,affected:preview.affected.map(r=>r.id)});applyPreferences(result);renderSettings(result);say('Storage preference saved.');}return;
    }
  }
  review=window.createRecorderReview({root,screen,dock,audio,state,esc,icon,api,seek,say,playing,pause:pausePlayback,updatePlayer,confirm,
    corrected:async d=>{state.detail=d;if(state.player?.id===d.id)state.player=d;await loadLibrary();renderDetail();updatePlayer();}});
  root.addEventListener('click',event=>{
    const wave=event.target.closest('[data-wave-id]');
    if(wave){const bounds=wave.getBoundingClientRect();if(bounds.width)seekWave(wave,Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width))*Number(wave.getAttribute('aria-valuemax'))).catch(e=>say(e.message,true));return;}
    const segment=event.target.closest('[data-transcript-seek]');
    if(segment){if(!window.getSelection()?.toString())seek(Number(segment.dataset.transcriptSeek),playing()).catch(e=>say(e.message,true));return;}
    const target=event.target.closest('button');
    if(!target){
      const card=event.target.closest('[data-record-id]');
      if(card&&!event.target.closest('a,input,select,textarea,[contenteditable=true],[role=button]')&&!window.getSelection()?.toString())go('detail',card.dataset.recordId).catch(e=>say(e.message,true));
      return;
    }
    if(target.disabled||dialog.contains(target))return;
    if(!['action','go','open','playId','keep','restore','purge','seek','searchOpen','editLine'].some(key=>target.dataset[key]!==undefined))return;
    target.disabled=true;perform(target).catch(e=>say(e.message,true)).finally(()=>{if(target.isConnected)target.disabled=false;});
  });
  root.addEventListener('input',event=>{
    if(review?.input(event))return;
    if(event.target.id==='library-search'){state.query=event.target.value;renderRows();}
    if(event.target.id==='global-search')searchResults();
    if(event.target.id==='transcript-search'){state.find=event.target.value;state.findIndex=0;renderLines();paintFind(true);}
  });
  root.addEventListener('change',event=>{
    if(review?.input(event))return;
    if(event.target.id==='playback-mode')setPlayback(event.target.value).catch(e=>say(e.message,true));
    if(event.target.id==='playback-speed'){state.speed=Number(event.target.value);audio.playbackRate=state.speed;}
    if(['recording-mic','recording-system'].includes(event.target.id))startMeter().catch(e=>say(e.message,true));
  });
  // Mouse buttons 3 and 4 are Back and Forward.
  for(const type of ['mousedown','mouseup','auxclick'])document.addEventListener(type,event=>{
    if(event.button!==3&&event.button!==4)return;
    event.preventDefault();if(type==='mouseup')step(event.button===3?-1:1).catch(e=>say(e.message,true));
  });
  document.addEventListener('keydown',event=>{
    if(event.altKey&&!event.ctrlKey&&!event.shiftKey&&(event.key==='ArrowLeft'||event.key==='ArrowRight')){
      event.preventDefault();step(event.key==='ArrowLeft'?-1:1).catch(e=>say(e.message,true));return;
    }
    if(review?.keydown(event))return;
    const element=event.target instanceof Element?event.target:null;
    const editable=element?.closest('input,textarea,select,[contenteditable=true]');
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){event.preventDefault();openSearch().catch(e=>say(e.message,true));return;}
    if(searchDialog.open){
      const results=[...searchDialog.querySelectorAll('[data-search-open]')],index=results.indexOf(document.activeElement);
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();results[(index+(event.key==='ArrowDown'?1:-1)+results.length)%results.length]?.focus();}
      if(event.key==='Enter'&&event.target.id==='global-search'){event.preventDefault();results[0]?.click();}return;
    }
    if(dialog.open)return;
    const wave=element?.closest('[data-wave-id]');
    if(event.key==='Escape'&&smallWindow.matches&&root.classList.contains('sidebar-open')){event.preventDefault();closeSidebar();document.getElementById('sidebar-toggle').focus();return;}
    if(wave&&['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){
      event.preventDefault();const current=Number(wave.getAttribute('aria-valuenow')),total=Number(wave.getAttribute('aria-valuemax'));
      seekWave(wave,event.key==='Home'?0:event.key==='End'?total:current+(event.key==='ArrowLeft'?-5:5)).catch(e=>say(e.message,true));return;
    }
    const segment=element?.closest('[data-transcript-seek]');
    if(segment&&(event.key==='Enter'||event.key===' ')){event.preventDefault();seek(Number(segment.dataset.transcriptSeek),playing()).catch(e=>say(e.message,true));return;}
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='f'){
      event.preventDefault();if(state.page==='detail')screen.querySelector('[data-action="find"]').click();else document.getElementById('library-search')?.focus();return;
    }
    if(event.target.id==='transcript-search'&&event.key==='Enter'){event.preventDefault();screen.querySelector(`[data-action="find-${event.shiftKey?'prev':'next'}"]`)?.click();return;}
    if(event.target.id==='transcript-search'&&event.key==='Escape'){event.preventDefault();screen.querySelector('[data-action="find-close"]').click();return;}
    if(event.key==='Escape'&&state.more){state.more=false;document.getElementById('conversation-menu')?.setAttribute('hidden','');screen.querySelector('[data-action="more"]')?.setAttribute('aria-expanded','false');}
    if(!editable&&!element?.closest('button')&&state.player){
      if(event.code==='Space'){event.preventDefault();dock.querySelector('[data-action="play"]')?.click();}
      if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();seek(state.position+(event.key==='ArrowLeft'?-5:5),!audio.paused).catch(e=>say(e.message,true));}
    }
  });
  screen.addEventListener('wheel',()=>{
    if(state.page==='detail'&&state.follow&&!audio.paused){state.follow=false;screen.querySelector('[data-action="follow"]')?.setAttribute('aria-pressed','false');}
  },{passive:true});
  const outsideSearch=event=>{const rect=searchDialog.getBoundingClientRect();return event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom;};
  let searchBackdropPress=false;
  searchDialog.addEventListener('pointerdown',event=>{searchBackdropPress=event.target===searchDialog&&outsideSearch(event);});
  searchDialog.addEventListener('click',event=>{if(searchBackdropPress&&event.target===searchDialog&&outsideSearch(event))searchDialog.close();searchBackdropPress=false;});
  searchDialog.addEventListener('close',()=>{searchBackdropPress=false;});
  smallWindow.addEventListener('change' ,()=>{closeSidebar();syncSidebar();});
  window.recorderNavigate=page=>{if(['library','kept','check','live','settings','deleted'].includes(page))go(page).catch(e=>say(e.message,true));};
  async function connect(){if(state.connected)return;state.connected=true;await loadLibrary();await go(state.page);say('Ready. Ctrl K searches your recordings.');window.pywebview.api.shown();}
  window.addEventListener('pywebviewready',()=>connect().catch(e=>say(e.message,true)));
  if(window.pywebview?.api?.call)connect().catch(e=>say(e.message,true));
  setInterval(async()=>{
    if(!state.connected||state.poll)return;state.poll=true;const route=state.route;
    try {
      if(state.page==='check'&&state.meter){const result=await api('meter');if(route===state.route)updateMeters(result);}
      else {
        const live=(await api('live')).session;if(route!==state.route)return;
        const previous=state.live;state.live=live;navigation();
        if(state.page==='live'){
          const signature=s=>s?JSON.stringify([s.id,s.title,s.version,s.recording,s.finished,s.waiting,s.offline,s.error,s.problems]):'';
          if(signature(previous)!==signature(live))renderLive();
          else if(live){const clock=screen.querySelector('.rr-live-time');if(clock)clock.textContent=stamp(live.seconds);screen.querySelectorAll('[data-live-meter]').forEach(bar=>{const rms=live[bar.dataset.liveMeter]?.live||0;bar.style.width=(rms?Math.min(100,Math.max(0,(20*Math.log10(Math.max(1,rms)/32768)+60)/60*100)):0)+'%';});}
        }
        const selected=state.page==='detail'?state.detail:null;
        if(selected&&(selected.busy||selected.retry?.running||selected.live&&!selected.live.finished)){
          const d=await api('detail',{id:selected.id});if(route!==state.route)return;
          const controls=selected.busy!==d.busy||selected.has_transcript!==d.has_transcript||selected.retry?.running!==d.retry?.running||selected.live?.finished!==d.live?.finished;
          if(state.player?.id===d.id){state.player=d;if(waveSignature(d)!==waveSignature(selected)){renderPlayer();loadWaveform(d);}}
          state.detail=d;if(controls)renderDetail();else {const banner=document.getElementById('detail-banner');banner.textContent=detailBanner(d);banner.hidden=!banner.textContent;renderLines();}
        }
        if(Date.now()-state.lastList>5000){await loadLibrary();if(route!==state.route)return;const signature=librarySignature();if(['library','kept'].includes(state.page)&&signature!==state.listSignature){renderRows();state.listSignature=signature;}}
      }
    }catch(e){if(state.currentError!==e.message){state.currentError=e.message;say(e.message,true);}}
    finally {state.poll=false;}
  },500);
  syncSidebar();
})();
