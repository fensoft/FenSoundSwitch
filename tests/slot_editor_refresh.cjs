// Hardware-free regression: node tests/slot_editor_refresh.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8');

async function main() {
  const receiver = { plugin_id: 'onkyo-volume', profile_id: 'new-profile' };
  const original = { receiver: { plugin_id: 'onkyo-volume', profile_id: 'old-profile' }, input: '01' };
  const fields = [
    { getAttribute: () => 'receiver', dataset: {}, value: JSON.stringify(receiver), selectedOptions: [{ dataset: { json: 'true' } }] },
    { getAttribute: () => 'input', dataset: {}, value: '10' },
  ];
  const container = {
    querySelectorAll: selector => selector === '[name]' ? fields : [],
    replaceChildren() { fields.length = 0; }, append() {}, querySelector() { return null; },
  };
  const controls = { '#slot-fields': container };
  const requests = [], timers = [];
  let loading = true;
  const editor = { row: { _parameters: original }, target: {}, refreshActionId: 'refresh-inputs' };
  const context = {
    state: { slotEditor: editor },
    document: { querySelector: id => controls[id] || (controls[id] = {}) },
    window: { setTimeout: fn => timers.push(fn) },
    safeText: (value, fallback = '') => typeof value === 'string' ? value : fallback,
    safeArray: value => Array.isArray(value) ? value : [],
    t: value => value, sourceText: value => value,
    element: () => ({}), syncConditionalFields() {},
    nativeRequest: async (method, args) => {
      requests.push({ method, args });
      return method === 'slot.ui' ? {
        state: loading ? 'loading' : 'ready', fields: [],
        actions: [{ id: 'refresh-inputs', kind: 'action', label: 'Refresh input names' }],
      } : {};
    },
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('async function loadSlotEditor('), source.indexOf('async function saveSlotEditor(')), context);
  await context.refreshSlotEditor();
  loading = false;
  await timers.shift()();
  // The timer callback starts the async poll but does not return its promise.
  await require('node:timers/promises').setImmediate();
  const expected = { receiver, input: '10' };
  assert.deepEqual(JSON.parse(JSON.stringify(requests[0].args.values)), expected);
  for (const request of requests.filter(item => item.method === 'slot.ui')) {
    assert.deepEqual(JSON.parse(JSON.stringify(request.args.parameters)), expected);
  }
  assert.equal(requests.filter(item => item.method === 'slot.ui').length, 2);
  assert.equal(editor.row._parameters, original); // Cancel still leaves saved action untouched.
  assert.equal(controls['#slot-refresh'].textContent, 'Refresh input names');
  assert.equal(controls['#slot-save'].hidden, false);
}

main().then(() => console.log('Slot refresh preserves draft selections through polling.'));
