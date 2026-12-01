export type RadarrDraft = { magnet:string; title:string; movie_id:number|null; indexer_id:number; size_bytes:number|null };
export type RadarrCatalog = { configured:boolean; url:string|null; version:string|null; movies:{id:number;title:string;year:number;profile:string;monitored:boolean}[]; indexers:{id:number;name:string;seed_ratio:number|null;seed_time:number|null}[] };
export type ReleaseReview = { title:string;info_hash:string;movie_id:number;movie_title:string;year:number;profile:string;quality:string;indexer:string|null;indexer_id:number;size_bytes:number|null;warnings:string[];url:string };
export type SubmissionResult = { id:string;info_hash:string;movie_id:number;title:string;state:'sending'|'unconfirmed'|'rejected'|'grabbed'|'imported';message:string;reasons:string[] };
export type RadarrState = { catalog:RadarrCatalog|null;draft:RadarrDraft;review:ReleaseReview|null;result:SubmissionResult|null;busy:string;error:string };
const emptyDraft = ():RadarrDraft => ({magnet:'',title:'',movie_id:null,indexer_id:0,size_bytes:null});
export function gibibytes(value:string):number|null {
  if(!value.trim()) return null;
  const number=Number(value);
  if(!Number.isFinite(number)||number<=0||number>1e15/1073741824) throw new Error('Enter a positive size in GiB.');
  return Math.round(number*1073741824);
}
export function releaseSize(bytes:number|null):string { return bytes===null?'Not supplied':`${(bytes/1073741824).toLocaleString(undefined,{maximumFractionDigits:2})} GiB`; }
export class RadarrForm {
  state:RadarrState={catalog:null,draft:emptyDraft(),review:null,result:null,busy:'',error:''};
  private controller=new AbortController();
  private disposed=false;
  private revision=0;
  private requestId:string|null=null;
  constructor(private publish:(state:RadarrState)=>void,private fetcher:typeof fetch=(...args)=>fetch(...args),private uuid:()=>string=()=>crypto.randomUUID()) {}
  private update(changes:Partial<RadarrState>) { if(!this.disposed){this.state={...this.state,...changes};this.publish(this.state);} }
  private async request<T>(path:string,body?:unknown):Promise<T> {
    const response=await this.fetcher('/api/radarr/'+path,{method:body===undefined?'GET':'POST',cache:'no-store',credentials:'same-origin',
      headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body),
      signal:AbortSignal.any([this.controller.signal,AbortSignal.timeout(45000)])});
    if(!response.ok){let message='Could not complete the request.';try{const data=await response.json();if(typeof data.detail==='string')message=data.detail;}catch{/* Keep a safe fallback. */}throw new Error(message);}
    return response.json();
  }
  edit(changes:Partial<RadarrDraft>) {
    if(this.disposed||this.state.busy)return;
    this.revision++;this.requestId=null;this.update({draft:{...this.state.draft,...changes},review:null,error:''});
  }
  async load() {
    if(this.disposed||this.state.busy)return;
    this.update({busy:'loading',error:''});
    try{this.update({catalog:await this.request<RadarrCatalog>('catalog')});}catch(error){this.update({error:error instanceof Error?error.message:'Could not connect to Radarr.'});}finally{this.update({busy:''});}
  }
  async review() {
    if(this.disposed||this.state.busy)return;
    const revision=this.revision;
    this.update({busy:'reviewing',review:null,result:null,error:''});this.requestId=null;
    try{const review=await this.request<ReleaseReview>('preview',this.state.draft);if(revision===this.revision)this.update({review});}
    catch(error){this.update({error:error instanceof Error?error.message:'Could not review this release.'});}finally{this.update({busy:''});}
  }
  async submit() {
    if(this.disposed||this.state.busy||!this.state.review)return;
    const review=this.state.review;
    this.requestId??=this.uuid();const id=this.requestId;
    this.update({busy:'sending',error:''});
    try{const result=await this.request<SubmissionResult>('submissions',{...this.state.draft,title:review.title,movie_id:review.movie_id,indexer_id:review.indexer_id,size_bytes:review.size_bytes,request_id:id});this.requestId=result.id;this.update({result});}
    catch(error){this.update({result:{id,info_hash:review.info_hash,movie_id:review.movie_id,title:review.title,state:'unconfirmed',
      message:'The outcome is unconfirmed. Check status or Radarr history before retrying. Nothing will be automatically resubmitted.',reasons:[]},error:error instanceof Error?error.message:'The connection was interrupted.'});}
    finally{this.update({busy:''});}
  }
  async check() {
    if(this.disposed||this.state.busy||!this.state.result)return;
    this.update({busy:'checking',error:''});
    try{this.update({result:await this.request<SubmissionResult>('submissions/'+encodeURIComponent(this.state.result.id))});}
    catch(error){this.update({error:error instanceof Error?error.message:'Could not check the submission.'});}finally{this.update({busy:''});}
  }
  clear() { if(this.disposed||this.state.busy)return;this.revision++;this.requestId=null;this.update({draft:emptyDraft(),review:null,result:null,error:''}); }
  dispose() { this.disposed=true;this.revision++;this.controller.abort(); }
}
