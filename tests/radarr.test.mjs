import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import ts from 'typescript';
import { compile } from 'svelte/compiler';
const source=readFileSync(new URL('../src/lib/radarr.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2023,module:ts.ModuleKind.ESNext}}).outputText;
const {RadarrForm,gibibytes,releaseSize}=await import(`data:text/javascript;base64,${Buffer.from(js).toString('base64')}`);
const review={title:'The.General.1926.1080p.BluRay',info_hash:'abc',movie_id:851,movie_title:'The General',year:1926,profile:'Any',quality:'Bluray-1080p',indexer:'Source',indexer_id:1,size_bytes:123,warnings:[],url:'https://radarr.test'};
const result={id:'request-one',info_hash:'abc',movie_id:851,title:review.title,state:'grabbed',message:'Started',reasons:[]};
const response=data=>new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}});
const deferred=()=>{let resolve;const promise=new Promise(done=>resolve=done);return{promise,resolve};};

test('Radarr page compiles for client and server and its route is recognized',()=>{
  const component=readFileSync(new URL('../src/components/RadarrSubmit.svelte',import.meta.url),'utf8');
  for(const generate of ['client','server'])assert.doesNotThrow(()=>compile(component,{filename:'RadarrSubmit.svelte',generate}));
  assert.match(readFileSync(new URL('../src/App.svelte',import.meta.url),'utf8'),/page === 'radarr-submit'/);
});
test('torrent sizes preserve missing values and reject invalid input',()=>{
  assert.equal(gibibytes(''),null);assert.equal(gibibytes('1.5'),1610612736);assert.equal(releaseSize(null),'Not supplied');
  for(const input of ['0','-1','NaN','Infinity','10000000'])assert.throws(()=>gibibytes(input));
});
test('review sends only draft details, and editing requires a new review',async()=>{
  const calls=[];const form=new RadarrForm(()=>{},async(path,options)=>{calls.push({path,options});return response(review);});
  form.edit({magnet:'magnet:example',title:'Release'});await form.review();assert.equal(form.state.review.title,review.title);
  assert.equal(calls[0].path,'/api/radarr/preview');assert.equal(calls[0].options.method,'POST');
  assert.equal(JSON.parse(calls[0].options.body).title,'Release');assert.equal(calls[0].options.cache,'no-store');
  form.edit({title:'Different release'});assert.equal(form.state.review,null);await form.submit();assert.equal(calls.length,1);
});
test('repeated clicks cannot submit twice and fields stay fixed while sending',async()=>{
  const pending=deferred();let posts=0;
  const form=new RadarrForm(()=>{},async path=>{if(path.endsWith('preview'))return response(review);posts++;return pending.promise;},()=>result.id);
  form.edit({magnet:'original'});await form.review();const sending=form.submit();await form.submit();form.edit({magnet:'changed'});
  assert.equal(form.state.draft.magnet,'original');assert.equal(posts,1);pending.resolve(response(result));await sending;
  assert.equal(form.state.result.state,'grabbed');assert.equal(form.state.busy,'');
});
test('an interrupted submission stays unconfirmed and explicit retry reuses the request ID',async()=>{
  const ids=[];let idsGenerated=0;let fail=true;
  const form=new RadarrForm(()=>{},async(path,options)=>{
    if(path.endsWith('preview'))return response(review);
    if(options.method==='POST'){ids.push(JSON.parse(options.body).request_id);if(fail)throw new Error('Connection lost');return response(result);}
    return response(result);
  },()=>{idsGenerated++;return result.id;});
  await form.review();await form.submit();assert.equal(form.state.result.state,'unconfirmed');assert.equal(ids.length,1);
  fail=false;await form.submit();assert.deepEqual(ids,[result.id,result.id]);assert.equal(idsGenerated,1);assert.equal(form.state.result.state,'grabbed');
});
test('checking an uncertain result uses GET only and follows the server submission ID',async()=>{
  const calls=[];
  const form=new RadarrForm(()=>{},async(path,options)=>{calls.push({path,options});return response(path.endsWith('preview')?review:result);},()=> 'different-local-id');
  await form.review();await form.submit();await form.check();
  const submitted=JSON.parse(calls.find(call=>call.path==='/api/radarr/submissions').options.body);
  assert.equal(submitted.movie_id,review.movie_id);assert.equal(submitted.title,review.title);assert.equal(submitted.size_bytes,review.size_bytes);
  assert.equal(calls.at(-1).path,'/api/radarr/submissions/request-one');assert.equal(calls.at(-1).options.method,'GET');
  assert.equal(calls.filter(call=>call.path==='/api/radarr/submissions'&&call.options.method==='POST').length,1);
});
test('disposal aborts requests and suppresses late page updates',async()=>{
  const pending=deferred();const updates=[];let signal;
  const form=new RadarrForm(state=>updates.push(state),async(_path,options)=>{signal=options.signal;return pending.promise;});
  const loading=form.load();const count=updates.length;form.dispose();assert.equal(signal.aborted,true);
  pending.resolve(response({configured:true,movies:[],indexers:[]}));await loading;assert.equal(updates.length,count);
});
test('safe API errors are shown and unavailable catalogs can be retried',async()=>{
  let success=false;
  const form=new RadarrForm(()=>{},async()=>success?response({configured:false,movies:[],indexers:[]}):new Response(JSON.stringify({detail:'Radarr did not accept its configured API key.'}),{status:502}));
  await form.load();assert.match(form.state.error,/configured API key/);assert.equal(form.state.busy,'');
  success=true;await form.load();assert.equal(form.state.error,'');assert.equal(form.state.catalog.configured,false);
});
