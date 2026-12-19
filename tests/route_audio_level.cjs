const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8');
async function main() {
  const saved = {endpoint_id: 'gone', display_name: 'Saved HDMI'};
  const input = {isConnected: true, value: JSON.stringify(saved), _allOptions: [], _renderOptions() {}};
  let buttons = [];
  const wrapper = {append(button) {buttons.push(button);}};
  input.closest = () => wrapper;
  let calls = [];
  const context = {
    state: {editor: {}}, sourceText: value => value, safeArray: value => value || [],
    safeText: value => value || '',
    element: (tag, properties) => properties,
    nativeRequest: async (method, args) => {calls.push({method, args}); return {state: 'ready', options: [{value: {endpoint_id: 'new', display_name: 'New HDMI'}, label: 'New HDMI'}]};},
    window: {setTimeout},
  };
  vm.createContext(context);
  const start = source.indexOf('async function refreshAudioLevelSources(');
  assert.notEqual(start, -1, 'source picker helper exists');
  vm.runInContext(source.slice(start, source.indexOf('function renderRouteWizard(', start)), context);
  await context.refreshAudioLevelSources(input);
  assert.equal(calls[0].method, 'route.audio-sources');
  assert.equal(input.value, JSON.stringify(saved));
  assert.ok(input._allOptions.some(option => option.value?.endpoint_id === 'gone'));
  assert.ok(input._allOptions.some(option => option.value?.endpoint_id === 'new'));
  input.isConnected = false;
  const before = input._allOptions;
  await context.refreshAudioLevelSources(input);
  assert.equal(input._allOptions, before, 'closed editor is not mutated');
  console.log('Audio source refresh preserves missing selection and ignores closed editors.');
}
main();
