const fs=require('fs'),path=require('path'),{spawn,spawnSync}=require('child_process');
const ROOT=path.join(process.env.LOCALAPPDATA,'SIGE-GNV-Dataset'),REPO=path.resolve(__dirname,'../..');
const cfg=JSON.parse(fs.readFileSync(path.join(ROOT,'mision-nocturna-activa.json'),'utf8').replace(/^\uFEFF/,''));
const STATE=cfg.estado,END=Date.parse(cfg.fin),PIDFILE=path.join(STATE,'supervisor.pid'),PYTHON=path.join(process.env.LOCALAPPDATA,'Programs/Python/Python312/python.exe');
function pid(p){try{return Number(fs.readFileSync(p));}catch{return 0;}}
function alive(p){if(!p)return false;try{process.kill(p,0);return true;}catch(e){return e.code==='EPERM';}}
function atomic(p,v){const t=p+'.'+process.pid+'.tmp';fs.writeFileSync(t,JSON.stringify(v,null,2));fs.renameSync(t,p);}
async function run(){fs.mkdirSync(STATE,{recursive:true});if(alive(pid(PIDFILE)))return;try{fs.unlinkSync(PIDFILE);}catch{}fs.writeFileSync(PIDFILE,String(process.pid),{flag:'wx'});let nextNote=0;
try{while(Date.now()<END){let worker=pid(path.join(STATE,'productivo.pid'));if(!alive(worker)&&END-Date.now()>60000){const fd=fs.openSync(path.join(STATE,'arranque.log'),'a');const c=spawn(PYTHON,['-B',path.join(__dirname,'nocturna_productiva_codex.py')],{cwd:REPO,windowsHide:true,stdio:['ignore',fd,fd]});fs.closeSync(fd);worker=c.pid;c.on('error',e=>fs.appendFileSync(path.join(STATE,'errores-supervisor.log'),e.message+'\n'));}
atomic(path.join(STATE,'supervisor.json'),{fecha:new Date().toISOString(),pid:process.pid,trabajador:worker,vivo:alive(worker),fin:cfg.fin,siguiente_revision:new Date(Math.min(END,Date.now()+30000)).toISOString()});
if(Date.now()>=nextNote){const text=`\nCodex ${new Date().toISOString()}: supervisor ${process.pid}, trabajador ${worker}, activo=${alive(worker)}; siguiente: lote pendiente; fin ${cfg.fin}. Checkpoint ${STATE}.\n`;for(const f of ['GEMINI.md','docs/COTIZADOR_CONTINUIDAD.md'])fs.appendFileSync(path.join(REPO,f),text);nextNote=Date.now()+240000;}
await new Promise(r=>setTimeout(r,Math.max(1,Math.min(30000,END-Date.now()))));}
const result=spawnSync(PYTHON,['-B',path.join(__dirname,'informe_nocturno_codex.py')],{cwd:REPO,windowsHide:true,timeout:300000});atomic(path.join(STATE,'supervisor-fin.json'),{fecha:new Date().toISOString(),informe_codigo:result.status});}finally{try{fs.unlinkSync(PIDFILE);}catch{}}}
run().catch(e=>{console.error(e);process.exitCode=1;});