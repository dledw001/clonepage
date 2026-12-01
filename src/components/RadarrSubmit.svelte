<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { ArrowUpRight, CheckCircle2, CircleAlert, Film, RefreshCw, Send } from '@lucide/svelte';
  import { iconSizes } from '../lib/icons';
  import { RadarrForm, gibibytes, releaseSize, type RadarrState } from '../lib/radarr';
  let formState=$state<RadarrState>({catalog:null,draft:{magnet:'',title:'',movie_id:null,indexer_id:0,size_bytes:null},review:null,result:null,busy:'',error:''});
  const form=new RadarrForm(next=>formState=next);
  let movieFilter=$state('');
  let size=$state('');
  let sizeError=$state('');
  let magnetInput:HTMLTextAreaElement|undefined=$state();
  let reviewHeading:HTMLHeadingElement|undefined=$state();
  let resultHeading:HTMLHeadingElement|undefined=$state();
  let errorFeedback:HTMLParagraphElement|undefined=$state();
  let focusedResult='';
  $effect(()=>{
    if(formState.busy)return;
    const mode=formState.error?'error':formState.result?'result':formState.review?'review':'';
    const key=mode+':'+(mode==='error'?formState.error:mode==='result'?`${formState.result?.id}|${formState.result?.state}`:formState.review?.title??'');
    if(!mode){focusedResult='';return;}
    if(key!==focusedResult){focusedResult=key;void tick().then(()=>{const target=mode==='error'?errorFeedback:mode==='result'?resultHeading:reviewHeading;target?.focus({preventScroll:true});target?.scrollIntoView({block:'start'});});}
  });
  const movies=$derived((formState.catalog?.movies??[]).filter(movie=>(movie.title+' '+movie.year).toLowerCase().includes(movieFilter.toLowerCase())));
  const selectedMovie=$derived(formState.catalog?.movies.find(movie=>movie.id===formState.draft.movie_id));
  const busy=$derived(Boolean(formState.busy));
  const pending=$derived(formState.result?.state==='unconfirmed'||formState.result?.state==='sending');
  const started=$derived(formState.result?.state==='grabbed'||formState.result?.state==='imported');
  function editSize(value:string){size=value;try{form.edit({size_bytes:gibibytes(value)});sizeError='';}catch(error){sizeError=error instanceof Error?error.message:'Check the size.';form.edit({size_bytes:null});}}
  function clear(){form.clear();movieFilter='';size='';sizeError='';void tick().then(()=>magnetInput?.focus());}
  onMount(()=>{void form.load();return()=>form.dispose();});
</script>

<section class="radarr-page" aria-labelledby="radarr-title">
  <header class="tool-heading"><div><h1 id="radarr-title"><Film size={iconSizes.page}/>Send to Radarr</h1><p>Submit a magnet link for a movie in your Radarr library.</p></div>
    {#if formState.catalog?.url}<a href={formState.catalog.url} target="_blank" rel="noopener noreferrer">Open Radarr<ArrowUpRight size={iconSizes.inline}/></a>{/if}
  </header>
  {#if formState.error}<p class="feedback error" role="alert" tabindex="-1" bind:this={errorFeedback}>{formState.error}</p>{/if}
  {#if !formState.catalog}
    <div class="panel"><p>{busy?'Connecting to Radarr…':'Could not load Radarr.'}</p><button disabled={busy} onclick={()=>form.load()}><RefreshCw size={iconSizes.action}/>Try again</button></div>
  {:else if !formState.catalog.configured}
    <div class="panel"><h2>Connect Radarr first</h2><p>Add RADARR_URL and RADARR_API_KEY to Clonepage’s server environment, then redeploy. The key stays on the server.</p><button disabled={busy} onclick={()=>form.load()}><RefreshCw size={iconSizes.action}/>Check connection</button></div>
  {:else}
    <form class="panel" onsubmit={event=>{event.preventDefault();if(!sizeError)void form.review();}}>
      <fieldset disabled={busy||pending||started}>
        <label for="magnet">Magnet link</label>
        <textarea bind:this={magnetInput} id="magnet" rows="3" required maxlength="16384" spellcheck="false" autocapitalize="off" autocomplete="off" placeholder="magnet:?xt=urn:btih:…" value={formState.draft.magnet} oninput={event=>form.edit({magnet:event.currentTarget.value})}></textarea>
        <label for="release-name">Release name <span>optional if included in the magnet</span></label>
        <input id="release-name" maxlength="250" spellcheck="false" placeholder="Movie.Title.2026.1080p.BluRay.x264-GROUP" value={formState.draft.title} oninput={event=>form.edit({title:event.currentTarget.value})}/>
        <p class="hint">Use the full release name so Radarr can identify its quality and language.</p>
        <div class="fields">
          <div><label for="movie-filter">Find a library movie <span>optional</span></label><input id="movie-filter" type="search" placeholder="Filter by title or year" bind:value={movieFilter}/>
            <label for="movie">Movie</label><select id="movie" value={formState.draft.movie_id??''} onchange={event=>form.edit({movie_id:Number(event.currentTarget.value)||null})}><option value="">Match from release name</option>{#if selectedMovie&&!movies.some(movie=>movie.id===selectedMovie.id)}<option value={selectedMovie.id}>{selectedMovie.title} ({selectedMovie.year})</option>{/if}{#each movies as movie(movie.id)}<option value={movie.id}>{movie.title} ({movie.year})</option>{/each}</select>
            <p class="hint">Movies must already be added to Radarr.</p></div>
          <div><label for="source-indexer">Source indexer</label><select id="source-indexer" value={formState.draft.indexer_id} onchange={event=>form.edit({indexer_id:Number(event.currentTarget.value)})}><option value="0">Not listed · download-client defaults</option>{#each formState.catalog.indexers as indexer(indexer.id)}<option value={indexer.id}>{indexer.name}</option>{/each}</select>
            <p class="hint">Choose where you found the release to apply that indexer’s existing seeding rules. Unlimited seeding prevents automatic removal.</p>
            <label for="release-size">Total torrent size (GiB) <span>optional</span></label><input id="release-size" type="number" min="0.000001" step="any" inputmode="decimal" value={size} aria-invalid={Boolean(sizeError)} oninput={event=>editSize(event.currentTarget.value)}/>
            {#if sizeError}<p class="error" role="alert">{sizeError}</p>{:else}<p class="hint">Uses the magnet’s exact size when available. 1 GiB = 1,073,741,824 bytes.</p>{/if}</div>
        </div>
      </fieldset>
      {#if !pending&&!started}<div class="actions"><button class="primary" type="submit" disabled={busy||Boolean(sizeError)}>{formState.busy==='reviewing'?'Reviewing…':'Review release'}</button></div>{/if}
    </form>
    {#if formState.review}
      <section class="panel review" aria-labelledby="review-title"><h2 id="review-title" tabindex="-1" bind:this={reviewHeading}>Review submission</h2><p class="release-name">{formState.review.title}</p>
        <dl><div><dt>Movie</dt><dd>{formState.review.movie_title} ({formState.review.year})</dd></div><div><dt>Existing quality profile</dt><dd>{formState.review.profile}</dd></div><div><dt>Parsed quality</dt><dd>{formState.review.quality}</dd></div><div><dt>Seeding rules</dt><dd>{formState.review.indexer??'Download-client defaults'}</dd></div><div><dt>Torrent size</dt><dd>{releaseSize(formState.review.size_bytes)}</dd></div></dl>
        {#if formState.review.warnings.length}<ul class="warnings">{#each formState.review.warnings as warning}<li>{warning}</li>{/each}</ul>{/if}
        <p class="hint">Radarr makes the final grab decision using its current rules. A successful grab enters its normal download and import workflow.</p>
        {#if !formState.result}<div class="actions"><button class="primary" disabled={busy} onclick={()=>form.submit()}><Send size={iconSizes.action}/>{formState.busy==='sending'?'Sending…':'Send to Radarr'}</button></div>{/if}
      </section>
    {/if}
    {#if formState.result}
      <section class="panel result" class:success={started} aria-live="polite" aria-atomic="true"><h2 tabindex="-1" bind:this={resultHeading}>{#if started}<CheckCircle2 size={iconSizes.section}/>{:else}<CircleAlert size={iconSizes.section}/>{/if}{formState.result.state==='imported'?'Movie imported':started?'Download started':pending?'Awaiting confirmation':'Release not grabbed'}</h2><p>{formState.result.message}</p>
        {#if formState.result.reasons.length}<ul>{#each formState.result.reasons as reason}<li>{reason}</li>{/each}</ul>{/if}
        <div class="actions">{#if pending||started}<button disabled={busy} onclick={()=>form.check()}><RefreshCw size={iconSizes.action}/>{formState.busy==='checking'?'Checking…':'Check status'}</button>{/if}
          {#if pending}<button disabled={busy} onclick={()=>form.submit()}>Retry same request</button>{/if}
          <button disabled={busy} onclick={clear}>New submission</button>
        </div><p class="hint">A grab confirms Radarr handed the torrent to your download client. Import and removal depend on download progress and your seeding and cleanup settings.</p>
      </section>
    {/if}
  {/if}
</section>

<style>
  .radarr-page { margin:0; padding-bottom:32px; }
  .tool-heading { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:16px; margin:0 0 24px; }
  h1 { font:inherit; display:flex; align-items:center; gap:12px; margin:0; font-size:26px; font-weight:600; }h1 :global(svg){color:var(--highlight);flex-shrink:0;}
  h2 { display:flex; align-items:center; gap:10px; font-size:var(--font-title); margin:0 0 12px; font-weight:600; }
  p { font-size:var(--font-body); line-height:1.65; margin:10px 0; }.tool-heading p,.hint,dt { color:var(--muted); }
  a { display:inline-flex; align-items:center; gap:5px; color:var(--highlight); text-decoration:none; }a:hover{text-decoration:underline;}
  .panel { background:var(--surface);border:1px solid var(--line);border-radius:var(--panel-radius);padding:24px;margin:0 0 24px;min-width:0; }
  fieldset { border:0; margin:0; padding:0; min-width:0; }
  label { display:block; margin:18px 0 8px; font-size:var(--font-body); }label:first-child{margin-top:0;}label span{color:var(--muted);font-size:var(--font-small);font-weight:400;}
  input,textarea,select { box-sizing:border-box;display:block;width:100%;min-width:0;color:var(--text);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px;font:inherit;font-size:16px; }
  textarea { resize:vertical;overflow-wrap:anywhere; }.fields { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px;margin-top:24px; }
  .hint { font-size:var(--font-small); margin:8px 0 0; }.actions { display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-top:20px; }
  button { display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:10px 16px;border:1px solid var(--line);border-radius:10px;background:var(--surface-hover);color:var(--text);font:inherit;cursor:pointer; }
  button.primary { background:var(--highlight);color:var(--bg);border-color:var(--highlight);font-weight:600; }button:disabled{cursor:default;opacity:.55;}
  :is(button,input,textarea,select,a):focus-visible{outline:2px solid var(--highlight);outline-offset:3px;}
  dl { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px 24px;margin:20px 0; }dt{font-size:var(--font-small);}dd{margin:4px 0 0;line-height:1.6;overflow-wrap:anywhere;}
  .release-name { overflow-wrap:anywhere; }.warnings,.error { color:var(--warning); }.warnings{padding-left:20px;font-size:var(--font-small);line-height:1.7;}.warnings li+li{margin-top:7px;}
  .feedback { border:1px solid var(--line);border-radius:12px;padding:16px; }.result :global(svg){flex-shrink:0;color:var(--warning);}.success :global(svg){color:var(--highlight);}.result ul{padding-left:20px;line-height:1.7;}
  @media(max-width:650px){.panel{padding:20px;}.fields,dl{grid-template-columns:1fr;gap:20px;}.tool-heading{margin-bottom:20px;}h1{font-size:23px;}.actions button{flex:1 1 auto;}}
</style>
