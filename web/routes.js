"use strict";

// Drafts are deliberately independent of polled snapshots and modal editors.
const routeWorkspace = { selected: null, drafts: new Map(), next: 0, mounted: null };

function routeFieldSection(key) {
  if (key === 'mqtt_audio_level_source') return 'audio';
  if (['route_type', 'mqtt_ha_id', 'mqtt_max_value'].includes(key)) return 'advanced';
  if (key.startsWith('mqtt_')) return 'mqtt';
  return 'command';
}

function createRouteDraft(route, fields) {
  const values = structuredClone(route?.values || {
    name: '', route_type: 'other', input_id: '', provider_id: '', mqtt_enabled: false,
    mqtt_audio_level_source: 'auto', mqtt_max_value: 100, mqtt_ha_name: '', mqtt_ha_id: ''
  });
  return { key: route?.id || `new-${++routeWorkspace.next}`, id: route?.id || null,
    values, fields: structuredClone(route?.form?.fields || fields),
    actions: structuredClone(route?.endpoint_actions || []),
    initial: JSON.stringify(values), dirty: false, disposed: false, advanced: false,
    requests: { input: 0, output: 0 }, pending: new Set(), errors: {}, saving: false };
}

function routeDraftPayload(draft) {
  const values = structuredClone(draft.values);
  for (const endpoint of ['input', 'output']) {
    const prefix = `${endpoint}__`;
    values[`${endpoint}_parameters`] = Object.fromEntries(Object.entries(values)
      .filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key.slice(prefix.length), value]));
  }
  if (!values.input_id) values.input_parameters = {};
  return values;
}

function routeRequestCurrent(draft, endpoint, revision) {
  return !draft.disposed && draft.requests[endpoint] === revision;
}

function routeFormValues(form) {
  const values = {};
  for (const input of form.querySelectorAll('[name]')) {
    values[input.name || input.getAttribute('name')] = input.dataset.hotkey !== undefined ? JSON.parse(input.dataset.hotkey)
      : input.type === 'checkbox' ? input.checked
      : input.type === 'number' && input.value !== '' ? Number(input.value)
      : input.selectedOptions?.[0]?.dataset.json === 'true' ? JSON.parse(input.value) : input.value;
  }
  return values;
}

function captureRouteDraft(draft, form) {
  Object.assign(draft.values, routeFormValues(form));
  draft.dirty = JSON.stringify(draft.values) !== draft.initial;
}

function openRouteWorkspace() {
  const draft = createRouteDraft(null, safeArray(state.snapshot?.forms?.route?.fields));
  routeWorkspace.drafts.set(draft.key, draft);
  routeWorkspace.selected = draft.key;
  if (state.page !== 'routes') switchPage('routes'); else renderRouteWorkspace();
  content.querySelector('[name="name"]')?.focus();
}

function routeDraftFor(route) {
  if (!routeWorkspace.drafts.has(route.id)) routeWorkspace.drafts.set(route.id, createRouteDraft(route, []));
  return routeWorkspace.drafts.get(route.id);
}

function routeText(text) { return sourceText(text); }

function renderRouteWorkspace() {
  const routes = safeArray(state.snapshot?.routes);
  for (const [key, draft] of routeWorkspace.drafts) {
    if (draft.id && !routes.some(route => route.id === draft.id)) {
      draft.disposed = true;
      routeWorkspace.drafts.delete(key);
    }
  }
  if (!routeWorkspace.drafts.has(routeWorkspace.selected)) {
    const route = routes.find(item => item.id === routeWorkspace.selected) || routes[0];
    routeWorkspace.selected = route ? routeDraftFor(route).key : null;
  }
  if (!routes.length && !routeWorkspace.selected) {
    content.replaceChildren(emptyState('⇄', t('route.emptyTitle'), t('route.emptyBody'), t('route.create'), openRouteWorkspace));
    routeWorkspace.mounted = null;
    return;
  }
  let workspace = content.querySelector('.route-workspace');
  if (!workspace) {
    workspace = element('div', {class: 'route-workspace'}, [
      element('nav', {class: 'route-list', 'aria-label': t('nav.routes')}),
      element('section', {class: 'route-detail', 'aria-label': routeText('Route configuration')})
    ]);
    content.replaceChildren(workspace);
    routeWorkspace.mounted = null;
  }
  const list = workspace.querySelector('.route-list');
  const entries = [...routes.map(route => ({key: route.id, route})),
    ...[...routeWorkspace.drafts.values()].filter(draft => !draft.id).map(draft => ({key: draft.key, draft}))];
  for (const node of [...list.children]) if (!entries.some(entry => entry.key === node.dataset.routeKey)) node.remove();
  for (const entry of entries) {
    let button = [...list.children].find(node => node.dataset.routeKey === entry.key);
    if (!button) {
      button = element('button', {type: 'button', class: 'route-list-item', 'data-route-key': entry.key}, [
        element('strong'), element('small'), element('span', {class: 'route-list-status'})
      ]);
      button.addEventListener('click', () => {
        if (entry.route) routeDraftFor(safeArray(state.snapshot.routes).find(item => item.id === entry.key) || entry.route);
        routeWorkspace.selected = entry.key;
        renderRouteWorkspace();
      });
      list.append(button);
    }
    const draft = routeWorkspace.drafts.get(entry.key);
    button.querySelector('strong').textContent = entry.route?.name || draft?.values.name || routeText('New route');
    button.querySelector('small').textContent = entry.route?.output?.name || routeText('Not saved');
    button.querySelector('.route-list-status').textContent = draft?.dirty ? routeText('Unsaved changes') : sourceText(entry.route?.summary || routeText('Not saved'));
    button.setAttribute('aria-pressed', String(entry.key === routeWorkspace.selected));
  }
  const draft = routeWorkspace.drafts.get(routeWorkspace.selected);
  if (!draft) return;
  if (routeWorkspace.mounted !== draft || !workspace.querySelector('.route-inline-form')) {
    mountRouteDraft(draft, workspace.querySelector('.route-detail'));
    routeWorkspace.mounted = draft;
  }
  updateRouteLiveState(draft);
}

function routeFieldForDraft(field, draft) {
  const next = {...field, options: field.options ? [...field.options] : undefined};
  if (next.key === 'mqtt_audio_level_source') { delete next.visible_when; next.label='Audio source'; }
  if (next.key.startsWith('input__') || next.key.startsWith('output__')) next.label=next.label?.replace(/^(Input|Output): /, '');
  const current = draft.values[next.key] ?? next.default;
  if (next.type === 'select') {
    next.options ||= [];
    if (current !== undefined && !next.options.some(option => JSON.stringify(option.value) === JSON.stringify(current))) {
      next.options.push({value: current, label: typeof current === 'object' ? current?.display_name || routeText('Saved source') : String(current)});
    }
    if (next.key === 'provider_id' && !current) next.options.unshift({value: '', label: routeText('Select an output')});
  }
  if (next.key === 'provider_id') next.label = 'Controlled device';
  if (next.key === 'input_id') next.label = 'Volume command input';
  return renderField(next, current);
}

function mountRouteDraft(draft, host) {
  const form = element('form', {class: 'route-inline-form'});
  const toolbar = element('header', {class: 'route-detail-heading'}, [element('h2', {text: draft.values.name || routeText('New route')}),
    element('span', {class: 'route-readiness muted'})]);
  const operations = element('div', {class: 'button-row'});
  operations.append(element('button', {type: 'button', class: 'text-button', text: routeText('Duplicate'), onclick: () => duplicateRouteDraft(draft)}));
  if (draft.id) operations.append(element('button', {type: 'button', class: 'text-button', text: t('common.remove'), onclick: () =>
    confirmAction(t('route.removeTitle'), t('route.removeMessage', {name: draft.values.name}), 'route.delete', {id: draft.id})}));
  toolbar.append(operations);
  const grid = element('div', {class: 'route-detail-grid'});
  const groups = {};
  for (const [key, label] of [['command','Device & controls'], ['audio','Measured audio source'], ['mqtt','MQTT / Home Assistant']]) {
    const panel = element('section', {class: `route-config-block route-block-${key}`});
    panel.append(element('h3', {text: routeText(label)}));
    groups[key] = element('div', {class: 'route-block-fields'});
    panel.append(groups[key]);
    grid.append(panel);
  }
  const advanced = element('details', {class: 'route-config-block route-block-advanced'});
  advanced.open = draft.advanced;
  advanced.addEventListener('toggle', () => { draft.advanced = advanced.open; });
  advanced.append(element('summary', {text: routeText('Advanced options')}));
  groups.advanced = element('div', {class: 'route-block-fields'});
  advanced.append(groups.advanced); grid.append(advanced);
  for (const field of draft.fields) groups[routeFieldSection(field.key)].append(routeFieldForDraft(field, draft));
  const meter = element('div', {class: 'route-audio-preview'}, [
    element('div', {class: 'route-meter-label'}, [element('span', {text: routeText('Maximum over 10 seconds')}), element('output', {class:'route-meter-value'})]),
    element('meter', {min: 0, max: 100, value: 0, 'aria-label': routeText('Measured audio level')})
  ]);
  groups.audio.append(meter);
  for (const endpoint of ['input','output']) {
    const area = element('div', {class: 'route-endpoint-actions', 'data-endpoint': endpoint});
    for (const action of draft.actions.filter(item => item.endpoint === endpoint)) {
      area.append(element('button', {type:'button', class:'secondary', text:sourceText(action.label), onclick: () => loadRouteEndpoint(draft, endpoint, action.id)}));
    }
    if (draft.errors[endpoint] && !area.children.length) {
      area.append(element('button', {type:'button', class:'secondary', text:t('common.refresh'), onclick:()=>loadRouteEndpoint(draft,endpoint)}));
    }
    groups.command.append(area);
  }
  const error = element('p', {class: 'inline-error route-form-error', role:'alert', hidden:''});
  const footer = element('footer', {class:'route-form-footer'}, [element('span', {class:'route-draft-status muted'}),
    element('div', {class:'button-row'}, [element('button',{type:'button',class:'secondary',text:t('common.cancel'),onclick:()=>cancelRouteDraft(draft)}),
      element('button',{type:'submit',class:'primary route-save',text:t('common.save')})])]);
  form.append(toolbar,grid,error,footer);
  host.replaceChildren(form);
  // Keep the entire inline form mounted during polling, including focus and caret.
  const changed = () => {
    captureRouteDraft(draft,form);
    syncConditionalFields(form);
    updateRouteDraftControls(draft,form);
    updateRouteLiveState(draft);
  };
  form.addEventListener('input', changed);
  form.addEventListener('change', changed);
  // Hotkey controls update data-hotkey on keydown rather than firing input.
  form.addEventListener('keyup', changed, true);
  for (const endpoint of ['input','output']) {
    const selector = form.querySelector(`[name="${endpoint === 'input' ? 'input_id' : 'provider_id'}"]`);
    selector?.addEventListener('change', () => loadRouteEndpoint(draft,endpoint));
  }
  form.addEventListener('submit', event => {event.preventDefault(); saveRouteDraft(draft,form);});
  syncConditionalFields(form);
  updateRouteDraftControls(draft,form);
  attachAudioLevelSources(form);
}

function updateRouteDraftControls(draft, form) {
  const busy = draft.pending.size > 0 || draft.saving;
  // Freeze only this draft while its captured payload is being committed.
  // Remember independently disabled controls (for example source discovery).
  for (const control of form.querySelectorAll('input, select, textarea, button')) {
    if (draft.saving && control.dataset.saveDisabled === undefined) {
      control.dataset.saveDisabled = String(control.disabled);
      control.disabled = true;
    } else if (!draft.saving && control.dataset.saveDisabled !== undefined) {
      control.disabled = control.dataset.saveDisabled === 'true';
      delete control.dataset.saveDisabled;
    }
  }
  form.querySelector('.route-save').disabled = busy || Object.keys(draft.errors).some(key => key !== 'save');
  form.querySelector('.route-save').textContent = draft.saving ? t('common.saving') : t('common.save');
  form.querySelector('.route-draft-status').textContent = busy ? routeText('Loading configuration…') : draft.dirty ? routeText('Unsaved changes') : '';
  const error = form.querySelector('.route-form-error');
  error.textContent = Object.values(draft.errors).join(' ');
  error.hidden = !error.textContent;
}

function updateRouteLiveState(draft) {
  if (routeWorkspace.mounted && routeWorkspace.mounted !== draft) return;
  const form = content.querySelector('.route-inline-form');
  if (!form) return;
  const route = safeArray(state.snapshot?.routes).find(item => item.id === draft.id);
  form.querySelector('.route-readiness').textContent = sourceText(route?.summary || routeText('Not saved'));
  const sameSource = JSON.stringify(draft.values.mqtt_audio_level_source) === JSON.stringify(route?.values?.mqtt_audio_level_source)
    && (draft.values.mqtt_audio_level_source !== 'auto' || Object.keys({...draft.values, ...route?.values})
      .filter(key => key === 'provider_id' || key.startsWith('output__'))
      .every(key => JSON.stringify(draft.values[key]) === JSON.stringify(route?.values?.[key])));
  const available = !state.failures && sameSource && route?.audio_level?.available && Number.isFinite(route.audio_level.value);
  const value = available ? route.audio_level.value : null;
  form.querySelector('.route-meter-value').textContent = draft.values.mqtt_audio_level_source === 'off' ? routeText('Disabled')
    : !sameSource ? routeText('Save to measure') : value === null ? t('common.unavailable') : `${value} %`;
  const meter = form.querySelector('meter');
  meter.hidden = value === null;
  meter.value = value ?? 0;
}

async function loadRouteEndpoint(draft, endpoint, actionId = null) {
  if (draft.disposed) return;
  const form = routeWorkspace.mounted === draft ? content.querySelector('.route-inline-form') : null;
  if (form) captureRouteDraft(draft,form);
  const revision = ++draft.requests[endpoint];
  const pluginId = draft.values[endpoint === 'input' ? 'input_id' : 'provider_id'];
  const prefix = `${endpoint}__`;
  const endpointValues = Object.fromEntries(Object.entries(draft.values).filter(([key])=>key.startsWith(prefix)).map(([key,value])=>[key.slice(prefix.length),value]));
  if (!actionId) {
    draft.fields = draft.fields.filter(field=>!field.key.startsWith(prefix));
    draft.actions = draft.actions.filter(action=>action.endpoint!==endpoint);
    for (const key of Object.keys(draft.values)) if(key.startsWith(prefix)) delete draft.values[key];
  }
  draft.pending.add(endpoint); delete draft.errors[endpoint];
  if (form) { mountRouteDraft(draft,form.parentElement); }
  try {
    const result = !pluginId ? null : await nativeRequest(actionId ? 'route.endpoint-action' : 'route.endpoint-form',
      actionId ? {endpoint,plugin_id:pluginId,action_id:actionId,values:endpointValues} : {endpoint,plugin_id:pluginId,parameters:{}});
    if (!routeRequestCurrent(draft,endpoint,revision)) return;
    let doc = result?.document;
    if (doc?.state === 'error') throw new Error(doc.description || t('error.pluginConfig'));
    const automatic = !actionId && safeArray(doc?.actions).find(action => action.kind === 'action' && action.auto === true);
    if (automatic) {
      const values = Object.fromEntries(safeArray(doc.fields).filter(field => field.value !== undefined).map(field => [field.id, field.value]));
      const update = await nativeRequest('route.endpoint-action', {endpoint, plugin_id:pluginId, action_id:automatic.id, values});
      if (!routeRequestCurrent(draft,endpoint,revision)) return;
      if (update?.status === 'update' && update.document) doc = update.document;
      if (doc?.state === 'error') throw new Error(doc.description || t('error.pluginConfig'));
    }
    const currentForm = routeWorkspace.mounted === draft ? content.querySelector('.route-inline-form') : null;
    if (currentForm) captureRouteDraft(draft,currentForm);
    draft.fields = draft.fields.filter(field=>!field.key.startsWith(prefix));
    for (const field of safeArray(doc?.fields)) {
      const key = prefix+field.id;
      draft.fields.push({...field,key,type:{integer:'number',choice:'select'}[field.type]||field.type,min:field.minimum,max:field.maximum});
      draft.values[key] = actionId && key in draft.values ? draft.values[key] : field.value;
    }
    draft.actions = [...draft.actions.filter(action=>action.endpoint!==endpoint),
      ...safeArray(doc?.actions).filter(action=>action.kind==='action'&&!action.hidden).map(action=>({...action,endpoint}))];
  } catch(error) {
    if(routeRequestCurrent(draft,endpoint,revision)) draft.errors[endpoint]=sourceText(safeText(error.message,t('error.pluginConfig')));
  } finally {
    if(routeRequestCurrent(draft,endpoint,revision)) {
      draft.pending.delete(endpoint); draft.dirty=true;
      if(routeWorkspace.mounted===draft) {const host=content.querySelector('.route-detail');if(host) mountRouteDraft(draft,host);}
    }
  }
}

async function saveRouteDraft(draft, form) {
  if(draft.disposed || draft.saving || draft.pending.size || Object.keys(draft.errors).some(key => key !== 'save') || !form.reportValidity()) return;
  captureRouteDraft(draft,form);
  const payload=routeDraftPayload(draft);
  draft.saving=true; delete draft.errors.save; updateRouteDraftControls(draft,form);
  try {
    const result=await nativeRequest('route.save',{...(draft.id?{id:draft.id}:{}),values:payload});
    draft.disposed=true;
    routeWorkspace.drafts.delete(draft.key);
    if(routeWorkspace.selected===draft.key) routeWorkspace.selected=result?.route_id || draft.id;
    if(routeWorkspace.mounted===draft) routeWorkspace.mounted=null;
    state.revision=-1;
    // Saving succeeded. A later refresh failure must never restore a new draft
    // that could create a second route on retry; normal polling will recover.
    try {
      const snapshot=await nativeRequest('snapshot.get',{revision:-1});
      if(snapshot && typeof snapshot==='object') {state.snapshot=snapshot;state.revision=snapshot.revision ?? -1;}
      if(state.page==='routes') renderRouteWorkspace();
    } catch (error) {
      if(form.isConnected) {
        form.querySelector('.route-save').disabled=true;
        form.querySelector('.route-draft-status').textContent=t('error.connection');
      }
    }
  } catch(error) {
    draft.disposed=false;
    routeWorkspace.drafts.set(draft.key,draft);
    draft.errors.save=sourceText(safeText(error.message,t('error.save')));
  } finally {
    draft.saving=false;
    if(form.isConnected && !draft.disposed) updateRouteDraftControls(draft,form);
  }
}

function cancelRouteDraft(draft) {
  if(draft.saving) return;
  draft.disposed=true; routeWorkspace.drafts.delete(draft.key); routeWorkspace.mounted=null;
  renderRouteWorkspace();
}

function duplicateRouteDraft(draft) {
  if(draft.saving || draft.pending.size) return;
  const form=routeWorkspace.mounted===draft?content.querySelector('.route-inline-form'):null;
  if(form) captureRouteDraft(draft,form);
  const copy=createRouteDraft({values:draft.values,form:{fields:draft.fields},endpoint_actions:draft.actions},[]);
  copy.values.name=`${draft.values.name} (${routeText('Copy')})`.slice(0,80);
  copy.values.mqtt_ha_id=`${homeAssistantId(draft.values.mqtt_ha_id || copy.values.name).slice(0,48)}_${Date.now().toString(36)}`;
  copy.values.mqtt_ha_name=copy.values.name;
  copy.dirty=true; routeWorkspace.drafts.set(copy.key,copy);routeWorkspace.selected=copy.key;renderRouteWorkspace();
}
