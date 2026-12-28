const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const test=require('node:test');
const assert=require('node:assert/strict');
const html=fs.readFileSync(path.join(__dirname,'../src/module/webroot/index.html'),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const resolver=script.slice(script.indexOf('async function resolveAncli()'),script.indexOf('let currentApps'));
const cancellable=script.slice(script.indexOf('function taskCancellable('),script.indexOf('function taskReadOnly('));
test('first load probes executable host path instead of relying on PATH',async()=>{
  assert.match(script,/let ANCLI = '\/data\/local\/tmp\/ancli\/bin\/ancli';/);
  const ctx=vm.createContext({ANCLI:'/data/local/tmp/ancli/bin/ancli',execCmd:async cmd=>{assert.match(cmd,/container status --json/);return {code:0,stdout:'/data/local/tmp/ancli/bin/ancli\n'};}});
  vm.runInContext(resolver,ctx); assert.equal(await ctx.resolveAncli(),'/data/local/tmp/ancli/bin/ancli');
});
test('only container install and app install/update are cancellable',()=>{
  const ctx=vm.createContext({});vm.runInContext(cancellable,ctx);
  for(const cmd of ['/data/adb/ksu/bin/ancli install codex-cli','ancli update agy','ancli container install --profile=minimal']) assert.equal(ctx.taskCancellable(cmd),true,cmd);
  for(const cmd of ['ancli reset','ancli uninstall codex-cli','ancli check','ancli container status --json']) assert.equal(ctx.taskCancellable(cmd),false,cmd);
});
test('successful module ZIP download automatically starts KernelSU installation',async()=>{
  const startAt=script.indexOf('async function startModuleDownload(');
  const start=script.slice(startAt,script.indexOf("document.getElementById('chanStable')",startAt));
  const els={
    aboutCheckResult:{},
    btnDownloadModule:{disabled:false,textContent:'',onclick:null},
    aboutDownloadProgress:{hidden:true},
    aboutDownloadMessage:{textContent:''},
  };
  let installPath='';
  const ctx=vm.createContext({
    document:{getElementById:id=>els[id]}, moduleDownloadBusy:false,
    data:{zip_url:'https://github.com/AHLLX/AnCLI/releases/download/v1.2.656-beta/ancli-68-v1.2.656-beta.zip'},
    currentModuleChannel:'beta', ANCLI:'ancli',
    setModuleCheckControls:()=>{}, setBusy:()=>()=>{}, uiText:key=>key,
    shQuote:value=>"'"+String(value).replace(/'/g,"'\\''")+"'",
    updateModuleDownloadProgress:()=>{}, consumeModuleDownloadOutput:()=>{},
    runBackground:async(cmd,preface,flags)=>{
      assert.match(cmd,/ download-module /);
      assert.ok(!flags.keepLog, 'download-module rejects --keep-log');
      return {status:'done',moduleDownloadPath:'/data/local/tmp/ancli/module-updates/ancli-68-v1.2.656-beta.zip'};
    },
    installDownloadedModule:async path=>{installPath=path;},
  });
  vm.runInContext(start,ctx);
  await ctx.startModuleDownload(ctx.data);
  assert.equal(installPath,'/data/local/tmp/ancli/module-updates/ancli-68-v1.2.656-beta.zip');
  assert.equal(els.aboutDownloadMessage.textContent,'aboutDownloadDone');
});
test('KernelSU install stages the verified ZIP outside shared storage and keeps retry available',async()=>{
  const startAt=script.indexOf('async function installDownloadedModule(');
  const endAt=script.indexOf('async function startModuleDownload(',startAt);
  const install=script.slice(startAt,endAt);
  let command='';
  const button={disabled:false,textContent:'',onclick:null};
  const message={textContent:''};
  const ctx=vm.createContext({
    moduleDownloadBusy:false, Date, setTimeout:()=>{}, window:{location:{reload:()=>{}}},
    shQuote:value=>"'"+String(value).replace(/'/g,"'\\''")+"'",
    setModuleCheckControls:()=>{}, setBusy:()=>()=>{}, uiText:key=>key,
    setModuleUpdateIndicator:()=>{},
    runBackground:async cmd=>{command=cmd;return {status:'done'};},
  });
  vm.runInContext(install,ctx);
  await ctx.installDownloadedModule('/data/local/tmp/ancli/module-updates/ancli-68-v1.2.656-beta.zip',button,message);
  assert.match(command,/cp '\/data\/local\/tmp\/ancli\/module-updates\/ancli-68-v1\.2\.656-beta\.zip' '\/data\/local\/tmp\/ancli-update-/);
  assert.match(command,/\/data\/local\/tmp\/ancli\/\.webui_upgrade/);
  assert.match(command,/'68'/);
  assert.match(command,/ksud module install '\/data\/local\/tmp\/ancli-update-/);
  assert.match(command,/rm -f '\/data\/local\/tmp\/ancli\/\.webui_upgrade'/);
  assert.equal(message.textContent,'aboutInstallDone');
});
test('first-run welcome guide chains into unconfigured agent memory prompt cleanly',()=>{
  assert.match(script,/function closeWelcomeGuide\(\)[\s\S]*?openMemoryPrompt\(\);/);
  assert.match(script,/maybeShowWelcomeGuide[\s\S]*?welcomeGuideNext'\)\?\.focus\(\)/);
  assert.doesNotMatch(script,/Ping 失败可能是 ICMP 被屏蔽/);
});

test('first proxy address is shown before validation and old results cannot overwrite direct mode',async()=>{
  const timers=[], states=[];
  let finish;
  const ctx=vm.createContext({
    document:{hidden:false,addEventListener(){}},window:{addEventListener(){}},
    updateMainProxyBadge:(...args)=>states.push(args),updateProxyIpBadges(){},
    setTimeout:fn=>timers.push(fn),setInterval:()=>1,clearInterval(){},proxyNetworkProbePromise:null,busy:0,execCmd:()=>new Promise(resolve=>{finish=resolve;}),
  });
  vm.runInContext(script.slice(script.indexOf('let proxyGeneration ='),script.indexOf('function renderProxyProbeResult')),ctx);
  ctx.showProxySnapshot({proxy_mode:'system',detected_proxy:'localhost:8888'});
  assert.deepEqual(states[0],['localhost:8888','system','unknown',null]);
  const pending=timers.shift()();
  ctx.showProxySnapshot({proxy_mode:'direct',detected_proxy:'localhost:8888'});
  finish({code:0,stdout:'mode=system\naddress=localhost:8888'});
  await pending;
  assert.deepEqual(states.at(-1),['','direct','unknown',null]);
  assert.equal(timers.length,0);
});

test('background proxy check updates mode when config switched to direct',async()=>{
  const timers=[], states=[];
  let finish;
  const ctx=vm.createContext({
    document:{hidden:false,addEventListener(){}},window:{addEventListener(){}},
    updateMainProxyBadge:(...args)=>states.push(args),updateProxyIpBadges(){},
    setTimeout:fn=>timers.push(fn),setInterval:()=>1,clearInterval(){},proxyNetworkProbePromise:null,busy:0,execCmd:()=>new Promise(resolve=>{finish=resolve;}),
  });
  vm.runInContext(script.slice(script.indexOf('let proxyGeneration ='),script.indexOf('function renderProxyProbeResult')),ctx);
  const state=ctx.showProxySnapshot({proxy_mode:'system',detected_proxy:'192.168.1.50:8080'});
  const pending=timers.shift()();
  finish({code:0,stdout:'mode=direct\naddress=\nvpn=not_detected\n'});
  await pending;
  assert.equal(state.mode,'direct');
  assert.equal(state.proxyUrl,'');
  assert.deepEqual(states.at(-1),['','direct','not_detected',null]);
});

test('autoDetectProxyOnWebOpen forwards VPN state for pure-TUN VPN without HTTP proxy',async()=>{
  const states=[];
  const ctx=vm.createContext({
    document:{hidden:false,addEventListener(){}},window:{addEventListener(){}},
    updateMainProxyBadge:(...args)=>states.push(args),updateProxyIpBadges(){},
    setTimeout:()=>{},setInterval:()=>1,clearInterval(){},proxyNetworkProbePromise:null,busy:0,lastProxyCheck:null,
    execCmd:async()=>({code:0,stdout:'system - connected\n'}),
  });
  vm.runInContext(script.slice(script.indexOf('let proxyGeneration ='),script.indexOf('function renderProxyProbeResult')),ctx);
  await ctx.autoDetectProxyOnWebOpen();
  assert.deepEqual(states.at(-1),['','system','connected',null]);
});

test('checkNetworkSignature triggers proxy refresh only when interfaces or global proxy change',async()=>{
  const calls=[], states=[];
  let sig='lo,wlan0,|null';
  const ctx=vm.createContext({
    document:{hidden:false,addEventListener(){}},window:{addEventListener(){}},
    updateMainProxyBadge:(...args)=>states.push(args),updateProxyIpBadges(){},
    setTimeout:()=>{},setInterval:()=>1,clearInterval(){},proxyNetworkProbePromise:null,busy:0,lastProxyCheck:null,
    execCmd:async cmd=>{
      calls.push(cmd);
      if(cmd.includes('/proc/net/dev'))return {code:0,stdout:sig+'\n'};
      return {code:0,stdout:'system 127.0.0.1:10808 connected\n'};
    },
  });
  vm.runInContext(script.slice(script.indexOf('let proxyGeneration ='),script.indexOf('function renderProxyProbeResult')),ctx);
  await ctx.checkNetworkSignature(); // seed baseline
  assert.equal(calls.length,1);
  await ctx.checkNetworkSignature(); // unchanged -> no dumpsys
  assert.equal(calls.length,2);
  sig='lo,wlan0,tun0,|null'; // VPN toggled on via Control Center
  await ctx.checkNetworkSignature();
  assert.equal(calls.length,4);
  assert.deepEqual(states.at(-1),['127.0.0.1:10808','system','connected',null]);
});

test('channel toggle updates immediately, coalesces rapid saves, and ignores stale config reads',async()=>{
  const store=new Map();
  const makeBtn=()=>({active:false,classList:{toggle(name,on){if(name==='active')this._on=on;},_on:false}});
  const els={chanStable:makeBtn(),chanBeta:makeBtn()};
  const calls=[];
  let releaseFirst;
  const ctx=vm.createContext({
    document:{getElementById:id=>els[id]||null},
    localStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v)},
    setModuleUpdateIndicator(){},
    ancli:cmd=>{calls.push(cmd);if(calls.length===1)return new Promise(r=>{releaseFirst=r;});return Promise.resolve('');},
  });
  const start=script.indexOf('let currentModuleChannel =');
  const end=script.indexOf('function setModuleCheckControls(');
  vm.runInContext(script.slice(start,end),ctx);
  // Stale config read started before user clicked beta must not revert beta back to stable.
  const staleGen=ctx.eval?0:vm.runInContext('channelSelectionGeneration',ctx);
  ctx.selectModuleChannel('beta');
  assert.equal(vm.runInContext('currentModuleChannel',ctx),'beta');
  assert.equal(store.get('ancli_update_channel'),'beta');
  ctx.selectModuleChannel('stable');
  ctx.selectModuleChannel('beta');
  assert.equal(calls.length,1);
  assert.equal(calls[0],'config --set update_channel=beta');
  assert.notEqual(staleGen,vm.runInContext('channelSelectionGeneration',ctx));
  releaseFirst('');
  await new Promise(r=>setImmediate(r));
  assert.equal(calls.length,2);
  assert.equal(calls[1],'config --set update_channel=beta');
  assert.equal(vm.runInContext('currentModuleChannel',ctx),'beta');
});
