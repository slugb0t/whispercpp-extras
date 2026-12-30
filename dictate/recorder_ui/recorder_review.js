// SPDX-License-Identifier: MIT
// Local correction controls and a fixed-playhead audio review surface.
window.createRecorderReview = function(env) {
  'use strict';
  const {root,screen,dock,audio,state,esc,icon,api,seek,say}=env;
  const sessions=new Map();
  let editor=null,drag=null,frame=0,loopSeeking=false,observer=null,lastCanvas=null,saving=false;
  const clamp=(n,a,b)=>Math.max(a,Math.min(b,n));
  const precise=n=>{n=Math.max(0,n||0);return `${Math.floor(n/60)}:${(n%60).toFixed(2).padStart(5,'0')}`;};
  const total=()=>state.player?.pieces.reduce((n,p)=>n+p.seconds,0)||0;
  function session(d=state.player){
    if(!d)return null;
    if(!sessions.has(d.id))sessions.set(d.id,{window:Math.min(30,Math.max(2,d.seconds)),range:null,loop:false});
    return sessions.get(d.id);
  }
  const control=(action,label,symbol,disabled=false,extra='')=>`<button type="button" class="rr-quiet rr-icon-button" data-action="${action}" aria-label="${esc(label)}" title="${esc(label)}" ${disabled?'disabled':''} ${extra}>${icon(symbol)}</button>`;
  function tools(d){
    const c=d.corrections||{};
    return control('correction-undo','Undo saved correction','undo',!c.undo||d.busy)+control('correction-redo','Redo saved correction','redo',!c.redo||d.busy);
  }
  function speaker(line,d){
    if(!d.corrections?.can_edit||d.busy||d.partial)return esc(line.who||'Audio');
    return `<button type="button" class="rr-speaker-button" data-edit-line="${esc(line.line_id)}" aria-label="Correct speaker and text: ${esc(line.who||'Audio')}" title="Correct speaker, text or timing">${esc(line.who||'Audio')}${icon('edit')}</button>${line.corrected?'<span class="rr-edited" title="Your saved correction" aria-label="Manually corrected">'+icon('check')+'</span>':''}`;
  }
  function rememberDraft(){
    if(!editor)return;
    const text=document.getElementById('correction-text');if(!text)return;
    editor.draft={text:text.value,start:Number(document.getElementById('correction-start').value),end:Number(document.getElementById('correction-end').value),
      speaker_key:document.getElementById('correction-speaker').value,overlap:document.getElementById('correction-overlap').checked,
      speaker_name:document.getElementById('correction-name').value};
    editor.character=Array.from(text.value.slice(0,text.selectionStart)).length;
  }
  function renderPanel(){
    const host=document.getElementById('correction-panel');if(!host)return;
    const d=state.detail,line=d?.lines.find(l=>l.line_id===editor?.id);
    host.hidden=!line;if(!line){host.innerHTML='';return;}
    const draft=editor.draft;
    const options=(d.speaker_options||[]).filter(s=>s.source===line.source);
    host.innerHTML=`<div class="rr-row rr-between rr-correction-heading"><h3>Correct this block</h3><div class="rr-row"><button type="button" class="rr-primary" data-action="correction-save" title="Save correction (Ctrl Enter)">${icon('check')}Save</button>${control('correction-close','Close correction controls','close')}</div></div><form id="correction-form"><div class="rr-fields"><label class="rr-field">Speaker for this block<select id="correction-speaker">${options.map(s=>`<option value="${esc(s.key)}" ${s.key===draft.speaker_key?'selected':''}>${esc(s.label)}</option>`).join('')}${line.source==='computer'?`<option value="__new__" ${draft.speaker_key==='__new__'?'selected':''}>New speaker…</option>`:''}</select></label><label class="rr-field">Voice name, across this recording<input id="correction-name" maxlength="80" value="${esc(draft.speaker_name)}" autocomplete="off"></label></div><label class="rr-field">Transcript<textarea id="correction-text" rows="4" maxlength="50000">${esc(draft.text)}</textarea></label><div class="rr-fields"><label class="rr-field">Start (seconds)<input id="correction-start" type="number" min="0" max="${d.seconds}" step="any" value="${draft.start}"></label><label class="rr-field">End (seconds)<input id="correction-end" type="number" min="0" max="${d.seconds}" step="any" value="${draft.end}"></label></div><label class="rr-check"><input id="correction-overlap" type="checkbox" ${draft.overlap?'checked':''}>Overlapping voices in this block</label><div class="rr-row"><button type="submit" class="rr-primary">${icon('check')}Save correction</button><button type="button" data-action="correction-split">${icon('split')}Split at playhead</button><button type="button" data-action="correction-merge">${icon('merge')}Merge next block</button></div><p class="rr-small">To split, place the text cursor between words and move the playhead to that point. Merge uses this block's speaker and overlap choice.</p><p class="rr-small">Saved locally with Undo. Corrections do not train the model.</p></form>`;
  }
  function setRange(start,end,fromEditor=false){
    const s=session();if(!s)return;
    const duration=total();
    if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end<=start||end>duration+.01)return;
    s.range={start:clamp(start,0,duration),end:clamp(end,0,duration)};
    if(editor&&!fromEditor){
      editor.draft.start=s.range.start;editor.draft.end=s.range.end;
      const a=document.getElementById('correction-start'),b=document.getElementById('correction-end');
      if(a)a.value=s.range.start.toFixed(2);if(b)b.value=s.range.end.toFixed(2);
    }
    update();
  }
  async function open(id){
    const d=state.detail,row=d?.lines.find(l=>l.line_id===id);if(!row||!d.corrections?.can_edit||d.busy)return;
    env.pause();
    editor={id,draft:{text:row.text,start:row.start,end:row.end,speaker_key:row.speaker_key,overlap:!!row.overlap,
      speaker_name:(d.speaker_options||[]).find(s=>s.key===row.speaker_key)?.label||row.who},character:0};
    setRange(row.start,row.end,true);renderPanel();
    await seek(row.start,false);document.getElementById('correction-panel')?.scrollIntoView({block:'nearest'});
    document.getElementById('correction-text')?.focus();
  }
  async function save(operation){
    if(saving)return;
    const d=state.detail;if(!d)return;
    rememberDraft();
    const payload={id:d.id,revision:d.corrections?.revision,operation};
    if(['edit','split','merge'].includes(operation)){
      if(!editor)return;
      payload.line_id=editor.id;payload.patch={...editor.draft};
      if(payload.patch.speaker_key==='__new__'){
        payload.patch.new_name=payload.patch.speaker_name;delete payload.patch.speaker_name;
      }
      if(operation==='split'){payload.at=state.position;payload.character=editor.character;}
    }
    const previous=new Set(d.lines.map(l=>l.line_id));
    saving=true;
    let result;
    try{result=await api('correct',payload);}finally{saving=false;}
    if(['undo','redo','latest'].includes(operation))editor=null;
    else if(editor){
      const row=operation==='split'?result.lines.find(l=>!previous.has(l.line_id)):result.lines.find(l=>l.line_id===editor.id);
      editor=row?{id:row.line_id,draft:{text:row.text,start:row.start,end:row.end,speaker_key:row.speaker_key,
        overlap:!!row.overlap,speaker_name:row.who},character:0}:null;
      if(row)setRange(row.start,row.end,true);
    }
    await env.corrected(result);
    say(operation==='undo'?'Correction undone.':operation==='redo'?'Correction restored.':'Correction saved on this PC.');
  }
  function action(target){
    if(target.dataset.editLine)return open(target.dataset.editLine).then(()=>true);
    const a=target.dataset.action,s=session();
    if(a==='correction-close'){editor=null;renderPanel();return true;}
    const operations={'correction-save':'edit','correction-split':'split','correction-merge':'merge','correction-undo':'undo','correction-redo':'redo'};
    if(operations[a])return save(operations[a]).then(()=>true);
    if(a==='correction-latest'){
      return env.confirm('Use the latest transcript?','<p>Your current corrections remain available with Undo.</p>','Use latest').then(accepted=>accepted?save('latest'):null).then(()=>true);
    }
    if(a==='review-zoom-in'||a==='review-zoom-out'){
      if(s)s.window=clamp(s.window*(a.endsWith('-in')?0.5:2),Math.min(2,total()),Math.max(2,total()));
      update();return true;
    }
    if(a==='review-select'){
      const duration=total(),length=Math.min(5,duration),start=clamp(state.position-length/2,0,Math.max(0,duration-length));
      setRange(start,start+length);return true;
    }
    if(a==='review-clear'){if(s){s.range=null;s.loop=false;}update();return true;}
    if(a==='review-loop'){
      if(!s?.range){say('Select a review range first.');return true;}
      s.loop=!s.loop;update();return s.loop?seek(s.range.start,true).then(()=>true):true;
    }
    return false;
  }
  function playerHTML(d){
    const duration=d.pieces.reduce((n,p)=>n+p.seconds,0),disabled=!duration||d.audio_errors.length;
    session(d);
    return `<div class="rr-review-picker" aria-label="Audio review"><div class="rr-review-top"><span class="rr-small">Drag audio beneath the playhead</span><div class="rr-row">${control('review-zoom-out','Zoom out waveform','minus',disabled)}<span class="rr-small" id="review-window"></span>${control('review-zoom-in','Zoom in waveform','plus',disabled)}${control('review-select','Select a five-second review range','selectRange',disabled)}${control('review-loop','Loop selected review range','loop',disabled,'aria-pressed="false"')}${control('review-clear','Clear review range','close',disabled)}</div></div><div class="rr-scrub-surface" id="review-scrub" role="slider" tabindex="${disabled?-1:0}" aria-label="Drag waveform under fixed playhead" aria-valuemin="0" aria-valuemax="${duration}" aria-valuenow="0" aria-disabled="${!!disabled}"><canvas id="review-wave" aria-hidden="true"></canvas><div class="rr-review-range" id="review-range" hidden></div><span class="rr-review-handle" id="review-in" role="slider" tabindex="0" aria-label="Review range start" hidden></span><span class="rr-review-handle" id="review-out" role="slider" tabindex="0" aria-label="Review range end" hidden></span><span class="rr-fixed-playhead" aria-hidden="true"></span></div><div class="rr-review-caption"><span id="review-position" class="rr-time"></span><span id="review-selection" class="rr-small"></span></div></div>`;
  }
  function paint(){
    frame=0;
    const canvas=document.getElementById('review-wave'),s=session();if(!canvas||!s)return;
    if(canvas!==lastCanvas){
      observer?.disconnect();lastCanvas=canvas;
      observer=new ResizeObserver(()=>update());observer.observe(canvas);
    }
    const surface=document.getElementById('review-scrub'),width=surface.clientWidth,height=64,duration=total();
    if(!width)return;
    const ratio=devicePixelRatio||1;
    if(canvas.width!==Math.round(width*ratio)||canvas.height!==Math.round(height*ratio)){canvas.width=Math.round(width*ratio);canvas.height=Math.round(height*ratio);}
    const ctx=canvas.getContext('2d');if(!ctx)return;
    ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,width,height);
    const waveColor=getComputedStyle(canvas).color,peaks=state.waves.get(state.player.id)?.peaks||[],left=state.position-s.window/2;
    const x=at=>width/2+(at-state.position)/s.window*width;
    ctx.fillStyle=waveColor;
    // Anchor each bar to recording time. Panning only translates its position;
    // it must not select a different peak for a stationary screen column.
    const barSeconds=s.window/width*5,first=Math.max(0,Math.floor(left/barSeconds)-1);
    const last=Math.min(Math.ceil(duration/barSeconds),Math.ceil((left+s.window)/barSeconds)+1);
    for(let bin=first;bin<last;bin++){
      const at=bin*barSeconds,from=Math.floor(at/Math.max(.001,duration)*peaks.length);
      const to=Math.min(peaks.length,Math.ceil(Math.min(duration,at+barSeconds)/Math.max(.001,duration)*peaks.length));
      let value=0;for(let index=from;index<to;index++)value=Math.max(value,peaks[index]||0);
      const h=3+Math.sqrt(clamp(value,0,1))*38;
      ctx.globalAlpha=at<=state.position?0.85:0.4;ctx.fillRect(x(at),32-h/2,3,h);
    }
    ctx.globalAlpha=1;ctx.fillStyle=waveColor;ctx.font='10px Segoe UI';
    const step=s.window<=4?0.5:s.window<=12?2:s.window<=40?5:10**Math.floor(Math.log10(s.window/5));
    for(let at=Math.ceil(Math.max(0,left)/step)*step;at<=Math.min(duration,left+s.window);at+=step){ctx.fillText(precise(at),x(at)+2,61);}
    const start=document.getElementById('review-in'),end=document.getElementById('review-out'),range=document.getElementById('review-range');
    range.hidden=start.hidden=end.hidden=!s.range;
    if(s.range){
      const a=clamp(x(s.range.start),0,width),b=clamp(x(s.range.end),0,width);
      range.style.left=a+'px';range.style.width=Math.max(0,b-a)+'px';
      for(const [handle,value] of [[start,s.range.start],[end,s.range.end]]){
        handle.style.left=clamp(x(value),2,width-2)+'px';handle.setAttribute('aria-valuemin','0');handle.setAttribute('aria-valuemax',String(duration));
        handle.setAttribute('aria-valuenow',String(value));handle.setAttribute('aria-valuetext',precise(value));
      }
    }
    surface.setAttribute('aria-valuenow',String(state.position));surface.setAttribute('aria-valuetext',`${precise(state.position)} of ${precise(duration)}`);
    document.getElementById('review-position').textContent=`${precise(state.position)} / ${precise(duration)}`;
    document.getElementById('review-window').textContent=s.window.toFixed(s.window<10?1:0)+'s view';
    document.getElementById('review-selection').textContent=s.range?`${precise(s.range.start)} - ${precise(s.range.end)} · ${(s.range.end-s.range.start).toFixed(2)}s`:'Select a range to review on repeat';
    dock.querySelector('[data-action="review-loop"]')?.setAttribute('aria-pressed',String(s.loop));
  }
  function update(){if(!frame)frame=requestAnimationFrame(paint);}
  function allowSeek(position){const s=session();if(s?.loop&&s.range&&(position<s.range.start||position>=s.range.end)){s.loop=false;update();}}
  function loopBoundary(ended=false){
    const s=session();if(!s?.loop||!s.range||drag||loopSeeking)return false;
    if(state.position>=s.range.end-.025||(ended&&state.player.pieces[state.piece].start+state.player.pieces[state.piece].seconds>=s.range.end-.025)){
      loopSeeking=true;seek(s.range.start,true).catch(e=>say(e.message,true)).finally(()=>{loopSeeking=false;});return true;
    }
    return false;
  }
  root.addEventListener('pointerdown',event=>{
    const surface=event.target.closest('#review-scrub');if(!surface||surface.getAttribute('aria-disabled')==='true'||event.button!==0)return;
    const s=session();if(!s)return;
    event.preventDefault();
    const handle=event.target.closest('.rr-review-handle');
    drag={pointer:event.pointerId,x:event.clientX,position:state.position,resume:env.playing(),surface,handle:handle?.id,range:s.range?{...s.range}:null};
    env.pause();try{surface.setPointerCapture(event.pointerId);}catch{}surface.classList.add('rr-dragging');
  });
  root.addEventListener('pointermove',event=>{
    if(!drag||drag.pointer!==event.pointerId)return;
    const s=session(),duration=total(),delta=(event.clientX-drag.x)/Math.max(1,drag.surface.clientWidth)*s.window;
    if(drag.handle&&drag.range){
      if(drag.handle==='review-in')setRange(clamp(drag.range.start+delta,0,drag.range.end-.05),drag.range.end);
      else setRange(drag.range.start,clamp(drag.range.end+delta,drag.range.start+.05,duration));
    }else {state.position=clamp(drag.position-delta,0,duration);env.updatePlayer();}
  });
  function endDrag(event,cancelled=false){
    if(!drag||drag.pointer!==event.pointerId)return;
    const current=drag;drag=null;
    current.surface.classList.remove('rr-dragging');if(current.surface.hasPointerCapture(event.pointerId))current.surface.releasePointerCapture(event.pointerId);
    if(cancelled){state.position=current.position;if(current.range)session().range=current.range;}
    else if(!current.handle&&Math.abs(event.clientX-current.x)<4){
      const rect=current.surface.getBoundingClientRect();state.position=clamp(current.position+(event.clientX-rect.left-rect.width/2)/rect.width*session().window,0,total());
    }
    const s=session();if(s.loop&&s.range)state.position=clamp(state.position,s.range.start,s.range.end-.01);
    if(!current.handle||current.resume)seek(state.position,current.resume).catch(e=>say(e.message,true));
    update();
  }
  root.addEventListener('pointerup',event=>endDrag(event));
  root.addEventListener('pointercancel',event=>endDrag(event,true));
  root.addEventListener('submit',event=>{if(event.target.id==='correction-form'){event.preventDefault();save('edit').catch(e=>say(e.message,true));}});
  function input(event){
    if(!event.target.closest('#correction-panel'))return false;
    if(event.target.id==='correction-speaker'){
      const option=state.detail.speaker_options.find(s=>s.key===event.target.value);
      document.getElementById('correction-name').value=option?.label||'';
    }
    rememberDraft();
    if(['correction-start','correction-end'].includes(event.target.id))setRange(editor.draft.start,editor.draft.end,true);
    return true;
  }
  function keydown(event){
    const target=event.target;
    if(editor&&target.closest('#correction-panel')&&(event.ctrlKey||event.metaKey)&&event.key==='Enter'){event.preventDefault();save('edit').catch(e=>say(e.message,true));return true;}
    if(['review-scrub','review-in','review-out'].includes(target.id)&&['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){
      event.preventDefault();const s=session(),step=event.shiftKey?1:.1,duration=total();
      if(target.id==='review-scrub')seek(event.key==='Home'?0:event.key==='End'?duration:state.position+(event.key==='ArrowLeft'?-step:step),env.playing()).catch(e=>say(e.message,true));
      else if(s.range){
        const field=target.id==='review-in'?'start':'end';
        const value=event.key==='Home'?0:event.key==='End'?duration:s.range[field]+(event.key==='ArrowLeft'?-step:step);
        setRange(field==='start'?clamp(value,0,s.range.end-.05):s.range.start,field==='end'?clamp(value,s.range.start+.05,duration):s.range.end);
      }
      return true;
    }
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='z'&&!target.closest('input,textarea,[contenteditable=true]')&&state.page==='detail'){
      event.preventDefault();save(event.shiftKey?'redo':'undo').catch(e=>say(e.message,true));return true;
    }
    if(event.key==='Escape'&&editor&&!target.closest('dialog')){editor=null;renderPanel();return true;}
    return false;
  }
  function navigate(){editor=null;drag=null;loopSeeking=false;for(const s of sessions.values())s.loop=false;}
  return {tools,speaker,renderPanel,playerHTML,update,action,input,keydown,allowSeek,loopBoundary,navigate,editing:()=>!!editor,isDragging:()=>!!drag};
};
