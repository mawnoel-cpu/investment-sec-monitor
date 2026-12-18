import test from 'node:test';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';

test('Render HTTP entrypoint serves shell and denies unauthenticated access',async()=>{
 const port=19081;
 const child=spawn(process.execPath,['index.mjs'],{
  cwd:process.cwd(),
  env:{...process.env,PORT:String(port),M2_API_TOKEN:'synthetic-test-token-with-at-least-32-characters',
   M2_READ_DATABASE_URL:'postgresql://m2_private_reader:fixture@fixture.neon.tech/neondb?sslmode=require'},
  stdio:['ignore','pipe','pipe']
 });
 let output='';
 child.stdout.on('data',b=>{output+=b.toString()});
 child.stderr.on('data',b=>{output+=b.toString()});
 try{
  let ready=false;
  for(let i=0;i<60;i++){
   if(child.exitCode!==null)break;
   try{const r=await fetch('http://127.0.0.1:'+port+'/');if(r.status===200){ready=true;break}}catch{}
   await new Promise(resolve=>setTimeout(resolve,100));
  }
  assert.ok(ready,'server did not become ready: '+output.slice(0,500));
  const root=await fetch('http://127.0.0.1:'+port+'/');
  assert.equal(root.status,200);
  assert.match(await root.text(),/Trading desk/);
  assert.equal((await fetch('http://127.0.0.1:'+port+'/api/v1/source-decision')).status,401);
  assert.equal((await fetch('http://127.0.0.1:'+port+'/api/v1/access',{method:'POST'})).status,405);
 }finally{child.kill('SIGTERM');if(child.exitCode===null)await Promise.race([once(child,'exit'),new Promise(r=>setTimeout(r,1500))]);}
});
