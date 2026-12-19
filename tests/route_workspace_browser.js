/* Hardware-free browser fixture. Load before the real app scripts. */
const fixtureSource = {endpoint_id: 'fixture-hdmi', display_name: 'HDMI — Salon'};
const fixtureFields = [
  {key:'name',type:'text',label:'Route name',required:true},
  {key:'input_id',type:'select',label:'Input',options:[{value:'',label:'None'},{value:'keyboard',label:'Keyboard'}]},
  {key:'provider_id',type:'select',label:'Output',required:true,options:[{value:'onkyo',label:'Onkyo / Integra'},{value:'ddc',label:'DDC / CI'}]},
  {key:'route_type',type:'select',label:'Type',options:[{value:'amplifier',label:'Amplifier'},{value:'monitor',label:'Monitor'},{value:'other',label:'Other'}]},
  {key:'mqtt_enabled',type:'boolean',label:'MQTT sync'},
  {key:'mqtt_profile_id',type:'select',label:'MQTT/HA configuration',visible_when:'mqtt_enabled',options:[{value:'home',label:'Home Assistant'}]},
  {key:'mqtt_ha_name',type:'text',label:'Home Assistant name',visible_when:'mqtt_enabled'},
  {key:'mqtt_ha_id',type:'text',label:'Home Assistant ID',visible_when:'mqtt_enabled'},
  {key:'mqtt_max_value',type:'number',label:'Maximum volume',min:1,max:100,visible_when:'mqtt_enabled'},
  {key:'mqtt_audio_level_source',type:'select',label:'Audio level source (10 s peak)',visible_when:'mqtt_enabled',options:[{value:'auto',label:'Automatic (route audio source)'},{value:'off',label:'Disabled'},{value:fixtureSource,label:fixtureSource.display_name}]}
];
function fixtureRoute(id,name,provider,level) {
  return {id,name,input:{name:'None'},output:{name:provider==='onkyo'?'Onkyo / Integra':'DDC / CI'},summary:'42%',enabled:true,
    audio_level:{value:level,available:true},values:{name,route_type:provider==='onkyo'?'amplifier':'monitor',input_id:'',provider_id:provider,
      output__profile:'living-room',mqtt_enabled:true,mqtt_profile_id:'home',mqtt_ha_name:name,mqtt_ha_id:id,mqtt_max_value:100,mqtt_audio_level_source:fixtureSource},
    form:{fields:[...fixtureFields,{key:'output__profile',type:'select',label:'Profile',options:[{value:'living-room',label:'TX-NR609 — Salon'}]}]},endpoint_actions:[]};
}
window.fixture = {calls:[],failSave:false,failRefresh:false,endpointWait:[],holdEndpoints:false,snapshot:{revision:1,
  application:{name:'FenSoundSwitch',version:'preview'},settings:{resolved_ui_language:'fr'},forms:{route:{fields:fixtureFields}},
  routes:[fixtureRoute('salon','Salon','onkyo',68),fixtureRoute('bureau','Bureau','ddc',23)],signals:[],integrations:[]}};
window.pywebview = {api:{request:async(method,params)=>{
  fixture.calls.push({method,params:structuredClone(params)});
  if(method==='snapshot.get') {
    if(fixture.failRefresh) return {ok:false,error:{message:'Simulated refresh failure'}};
    return {ok:true,result:structuredClone({...fixture.snapshot,revision:++fixture.snapshot.revision})};
  }
  if(method==='route.audio-sources') return {ok:true,result:{state:'ready',options:[{value:fixtureSource,label:fixtureSource.display_name}]}};
  if(method==='route.endpoint-form' || method==='route.endpoint-action') {
    if(fixture.holdEndpoints) return await new Promise(resolve=>fixture.endpointWait.push({params,resolve}));
    if(fixture.autoEndpoint && method==='route.endpoint-form') return {ok:true,result:{document:{fields:[],actions:[{kind:'action',auto:true,id:'discover',label:'Refresh'}]}}};
    return {ok:true,result:{document:{fields:params.plugin_id ? [{id:'profile',type:'choice',label:'Profile',value:'living-room',options:[{value:'living-room',label:params.plugin_id+' profile'}]}]:[],actions:[]}}};
  }
  if(method==='route.save') {
    if(fixture.holdSave) await new Promise(resolve=>{fixture.finishSave=resolve;});
    if(fixture.failSave) return {ok:false,error:{message:'Simulated validation failure'}};
    const id=params.id || 'created-'+fixture.snapshot.revision;
    const route=fixtureRoute(id,params.values.name,params.values.provider_id,0);
    route.values=structuredClone(params.values);
    fixture.snapshot.routes=fixture.snapshot.routes.filter(item=>item.id!==id).concat(route);
    return {ok:true,result:{route_id:id}};
  }
  return {ok:true,result:{}};
}}};

window.runRouteWorkspaceChecks = async () => {
  const checks=[];
  const check=(condition,label)=>{if(!condition) throw new Error(label);checks.push(label);};
  const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
  const input=(key)=>document.querySelector(`[name="${key}"]`);
  const change=(key,value)=>{const el=input(key); if(el.type==='checkbox') el.checked=value; else el.value=value; el.dispatchEvent(new Event('change',{bubbles:true}));};
  const select=(key,value)=>change(key,JSON.stringify(value));
  // Avoid nondeterministic background snapshots during this deterministic run.
  state.polling=true;
  const initialForm=document.querySelector('.route-inline-form');
  change('name','Edited room'); input('name').focus();
  initialForm.querySelector('details').open=true;
  state.snapshot.routes[0].audio_level.value=72;
  renderRouteWorkspace();
  check(document.querySelector('.route-inline-form')===initialForm && document.activeElement===input('name') && input('name').value==='Edited room','Polling preserves form, focus and text');
  document.querySelector('[data-route-key="bureau"]').click();
  document.querySelector('[data-route-key="salon"]').click();
  check(input('name').value==='Edited room','Route selection preserves draft');
  switchPage('actions'); switchPage('routes');
  check(input('name').value==='Edited room','Navigation preserves draft');
  change('mqtt_enabled',false);
  check(!input('mqtt_audio_level_source').closest('.field').hidden,'Source stays visible without MQTT');
  fixture.failSave=true;
  fixture.holdSave=true;
  const pendingSave=saveRouteDraft(routeWorkspace.mounted,document.querySelector('.route-inline-form'));
  check(input('name').disabled && input('provider_id').disabled && input('mqtt_audio_level_source').disabled,'Save freezes controls against lost edits');
  fixture.finishSave(); fixture.holdSave=false; await pendingSave;
  check(!input('name').disabled,'Save failure restores controls');
  check(!document.querySelector('.route-save').disabled && !document.querySelector('.route-form-error').hidden,'Save failure can be retried');
  fixture.failSave=false;
  await saveRouteDraft(routeWorkspace.mounted,document.querySelector('.route-inline-form'));
  const saved=fixture.calls.filter(call=>call.method==='route.save').at(-1).params.values;
  check(saved.input_id==='' && Object.keys(saved.input_parameters).length===0 && !saved.mqtt_enabled && saved.mqtt_audio_level_source.endpoint_id===fixtureSource.endpoint_id,'Save keeps empty input and independent source');
  fixture.holdEndpoints=true;
  select('provider_id','ddc'); select('provider_id','onkyo');
  check(document.querySelector('.route-save').disabled,'Save blocked while loading endpoint');
  const endpointReply=value=>({ok:true,result:{document:{fields:[{id:'profile',type:'text',label:'Profile',value}],actions:[]}}});
  fixture.endpointWait[1].resolve(endpointReply('newest')); await tick();
  fixture.endpointWait[0].resolve(endpointReply('stale')); await tick();
  check(input('output__profile').value==='newest','Out-of-order endpoint result ignored');
  fixture.holdEndpoints=false;
  fixture.autoEndpoint=true;
  select('provider_id','ddc'); await tick();
  check(fixture.calls.some(call=>call.method==='route.endpoint-action' && call.params.action_id==='discover'),'New endpoint runs declared automatic discovery');
  fixture.autoEndpoint=false;
  const originalId=routeWorkspace.mounted.values.mqtt_ha_id;
  duplicateRouteDraft(routeWorkspace.mounted);
  check(!routeWorkspace.mounted.id && routeWorkspace.mounted.values.mqtt_ha_id!==originalId,'Duplicate has new route and MQTT identity');
  const fresh=routeWorkspace.mounted;
  fixture.failRefresh=true;
  await saveRouteDraft(fresh,document.querySelector('.route-inline-form'));
  const saves=fixture.calls.filter(call=>call.method==='route.save').length;
  await saveRouteDraft(fresh,document.querySelector('.route-inline-form'));
  check(fresh.disposed && !routeWorkspace.drafts.has(fresh.key) && fixture.calls.filter(call=>call.method==='route.save').length===saves,'Refresh failure after save cannot duplicate creation');
  fixture.failRefresh=false;
  state.snapshot=structuredClone(fixture.snapshot); renderRouteWorkspace();
  const selected=state.snapshot.routes.find(route=>route.id===routeWorkspace.selected);
  selected.audio_level={value:null,available:false}; updateRouteLiveState(routeWorkspace.mounted);
  check(document.querySelector('meter').hidden && !document.querySelector('.route-meter-value').textContent.includes('0 %'),'Missing audio is unavailable, not zero');
  return checks;
};
