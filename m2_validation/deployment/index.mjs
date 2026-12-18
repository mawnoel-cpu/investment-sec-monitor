// Thin private reader. All financial calculations remain in the Python engine.
import { readFile } from 'node:fs/promises';
import { createHash, timingSafeEqual } from 'node:crypto';
import pg from 'pg';

const token=process.env.M2_API_TOKEN;
const connection=process.env.M2_READ_DATABASE_URL;
if (!token || token.length<32 || !connection) throw Error('Private service configuration required');
const url=new URL(connection);
if(!url.hostname.endsWith('.neon.tech') || url.username!=='m2_private_reader') throw Error('Read-only database identity required');
url.searchParams.delete('sslmode');url.searchParams.delete('channel_binding');
const pool=new pg.Pool({connectionString:url.href,max:2,connectionTimeoutMillis:10000,
 idleTimeoutMillis:10000,ssl:{rejectUnauthorized:true},statement_timeout:10000,query_timeout:12000});
pool.on('error',()=>{}); // Idle disconnects are recovered by the next query.
const headers={
 'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
 'X-Frame-Options':'DENY','Strict-Transport-Security':'max-age=31536000',
 'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
 'X-Robots-Tag':'noindex, nofollow, noarchive'};
const response=(data,status=200)=>Response.json(data,{status,headers});
function authorized(req){const given=Buffer.from(req.headers.get('authorization')||'');const expected=Buffer.from('Bearer '+token);return given.length===expected.length&&timingSafeEqual(given,expected);}
const hash=s=>createHash('sha256').update(s).digest('hex');
const assets=new Map([['/',['static/index.html','text/html; charset=utf-8']],['/static/app.js',['static/app.js','text/javascript; charset=utf-8']],['/static/style.css',['static/style.css','text/css; charset=utf-8']]]);

export default {async fetch(req){
 const target=new URL(req.url);
 if(target.protocol!=='https:')return response({error:'HTTPS required'},400);
 if(req.method!=='GET')return response({error:'Read-only research service'},405);
 if(target.pathname==='/robots.txt')return new Response('User-agent: *\nDisallow: /\n',{headers:{...headers,'Content-Type':'text/plain'}});
 if(assets.has(target.pathname)){
  const [path,type]=assets.get(target.pathname);
  return new Response(await readFile(new URL(path,import.meta.url)),{headers:{...headers,'Content-Type':type}});
 }
 if(!authorized(req))return response({error:'Research access token required'},401);
 if(target.pathname==='/api/v1/access')return response({access:'GRANTED',mode:'PRIVATE_SOURCE_RESEARCH',execution_authorized:false});
 if(target.search)return response({error:'Unexpected query parameters'},400);
 const allowed=new Set(['/api/v1/paper-account','/api/v1/source-decision','/api/v1/storage','/api/v1/source-research','/api/v1/paper-source-review']);
 if(!allowed.has(target.pathname))return response({error:'Unavailable on the private decision reader'},404);
 try{
  const result=await pool.query("SELECT payload,sha256 FROM m2_practice.artifacts WHERE kind='publication' AND name='m2-current' ORDER BY sequence DESC LIMIT 1");
  if(result.rows.length!==1)return response({error:'No verified publication is available'},503);
  const row=result.rows[0];if(hash(row.payload)!==row.sha256)throw Error('Integrity failure');
  const publication=JSON.parse(row.payload);let item=publication.endpoints[target.pathname];
  if(!item)return response({error:'Publication does not include this record'},404);
  const dependencies=await pool.query("SELECT DISTINCT ON(kind,name) kind,name,id FROM m2_practice.artifacts WHERE kind IN ('configuration','source_packet','research') ORDER BY kind,name,sequence DESC");
  const current=new Map(dependencies.rows.map(r=>[r.kind+':'+r.name,r.id]));
  if(!Array.isArray(publication.dependencies)||publication.dependencies.some(d=>current.get(d.kind+':'+d.name)!==d.id)){
   if((target.pathname==='/api/v1/source-decision'||target.pathname==='/api/v1/paper-source-review') && item.record)return response({status:'SUPERSEDED',current_outcome:'REJECT',actionable:false,execution_authorized:false,reason:'New source evidence or configuration superseded the previous assessment; fresh qualification required.'},409);
   return response({error:'Saved publication has been superseded; refresh required'},409);
  }
  // Expiry is checked at delivery, never just at publication time.
  if((target.pathname==='/api/v1/source-decision'||target.pathname==='/api/v1/paper-source-review') && item.record){
   const now=Date.now(),expiry=Date.parse(item.record.window.expires_at),recheck=Date.parse(item.record.window.recheck_at);
   if(!Number.isFinite(expiry)||!Number.isFinite(recheck))throw Error('Invalid decision window');
   if(now>=expiry)return response({...item,status:'EXPIRED',current_outcome:'REJECT',actionable:false});
   if(now>=recheck)return response({...item,status:'RECHECK_REQUIRED',actionable:false});
  }
  return response(item);
 }catch(err){
  const code=typeof err?.code==='string' && /^[A-Z0-9_]{2,12}$/.test(err.code)?err.code:'UNCLASSIFIED';
  const stage=code==='UNCLASSIFIED'?'query-or-integrity':'database';
  console.error('M2 research retrieval failed',JSON.stringify({stage,code}));
  return response({error:'Verified research is temporarily unavailable'},503);
 }
}};


// Render runs a conventional Node HTTP server behind its HTTPS proxy.
// Keep the exported fetch handler for isolated tests and other adapters.
if (process.argv[1] && import.meta.url === new URL('file://' + process.argv[1]).href) {
 const {createServer}=await import('node:http');
 const port=Number(process.env.PORT || 10000);
 if(!Number.isInteger(port) || port<1 || port>65535) throw Error('Invalid PORT');
 const server=createServer(async(req,res)=>{
  try{
   // Render terminates TLS upstream; do not trust a client-supplied protocol.
   const request=new Request('https://m2.internal'+(req.url||'/'),{
    method:req.method,headers:req.headers
   });
   const result=await (await import('./index.mjs')).default.fetch(request);
   res.writeHead(result.status,Object.fromEntries(result.headers));
   res.end(Buffer.from(await result.arrayBuffer()));
  }catch{
   res.writeHead(503,{'Content-Type':'application/json','Cache-Control':'no-store'});
   res.end('{"error":"Service temporarily unavailable"}');
  }
 });
 server.listen(port,'0.0.0.0',()=>console.log('M2 private reader listening'));
}
