import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {existsSync,mkdtempSync,readFileSync} from 'node:fs';
import {rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {basename,dirname,join,resolve} from 'node:path';
import {setTimeout as sleep} from 'node:timers/promises';

export async function waitFor(read, reason, timeout=17000) {
  const end=Date.now()+timeout;
  while(Date.now()<end){
    const result=await read();
    if(result)return result;
    await sleep(55);
  }
  throw new Error('timed out waiting for '+reason);
}

// Both browser acceptance entry points use a private local profile and page CDP target.
export async function openChromium() {
  const binary=[process.env.CHROME_PATH,
    join(process.env['ProgramFiles(x86)']||'', 'Microsoft/Edge/Application/msedge.exe'),
    join(process.env.ProgramFiles||'', 'Google/Chrome/Application/chrome.exe'),
    '/usr/bin/chromium','/usr/bin/google-chrome','/usr/bin/chromium-browser',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].find(p=>p && existsSync(p));
  if(!binary)throw new Error('set CHROME_PATH to an installed Chromium browser');
  const profile=mkdtempSync(join(tmpdir(),'sdd090-browser-'));
  const browser=spawn(binary,['--headless=new','--disable-gpu','--no-first-run','--disable-extensions',
    '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],
    {windowsHide:true,stdio:'ignore'});
  let socket,seq=0;
  const calls=new Map();
  async function close() {
    if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify({id:++seq,method:'Browser.close'}));
    if(browser.exitCode===null && !browser.signalCode)await Promise.race([once(browser,'exit'),sleep(2000)]);
    if(browser.exitCode===null && !browser.signalCode)browser.kill();
    socket?.close();
    if(dirname(resolve(profile))===resolve(tmpdir()) && basename(profile).startsWith('sdd090-browser-'))
      await rm(profile,{recursive:true,force:true,maxRetries:12,retryDelay:200});
  }
  try{
    const portFile=join(profile,'DevToolsActivePort');
    const port=await waitFor(()=>existsSync(portFile) && readFileSync(portFile,'utf8').split('\n')[0].trim(),'Chromium startup');
    const pages=await (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
    socket=new WebSocket(pages.find(p=>p.type==='page').webSocketDebuggerUrl);
    await once(socket,'open');
    socket.onmessage=e=>{
      const data=JSON.parse(e.data),call=calls.get(data.id);
      if(!call)return;
      calls.delete(data.id);
      if(data.error)call.reject(new Error(data.error.message));else call.resolve(data);
    };
    socket.onclose=()=>{
      for(const call of calls.values())call.reject(new Error('Chromium CDP connection closed'));
      calls.clear();
    };
    const send=(method,params={})=>new Promise((resolve,reject)=>{
      const id=++seq;calls.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params}));
    });
    async function evaluate(expression) {
      const response=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
      if(response.result.exceptionDetails)throw new Error(response.result.exceptionDetails.exception?.description || expression);
      return response.result.result.value;
    }
    return {send,evaluate,close};
  }catch(error){await close();throw error;}
}
