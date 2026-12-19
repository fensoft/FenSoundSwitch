// Hardware-free regression: node tests/route_mqtt_sync.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8');
async function main() {
  const requests = [];
  const wizard = {kind: 'route-wizard', step: 5, values: {input_id: '', input_parameters: {}, provider_id: 'test-output'}, documents: {input: {stale: true}}};
  let fields = {endpoint: 'fixture'};
  const context = {
    state: {editor: wizard}, safeText: value => value || '',
    collectEditorValues: () => fields, renderRouteWizard() {},
    nativeRequest: async (method, args) => {requests.push({method, args}); return {};},
    editorDialog: {close() {}}, pollSnapshot: async () => {},
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('async function loadRouteWizardDocument('), source.indexOf('async function invokeRouteWizardAction(')), context);
  vm.runInContext(source.slice(source.indexOf('async function advanceRouteWizard('), source.indexOf('function endpoint(')), context);
  await context.loadRouteWizardDocument('input');
  assert.equal(wizard.documents.input, null);
  await context.advanceRouteWizard();
  assert.equal(requests.length, 0); // Output settings precede optional MQTT.
  assert.equal(wizard.step, 6);
  fields = {mqtt_enabled: true, mqtt_profile_id: 'home', mqtt_ha_name: 'Room', mqtt_ha_id: 'room', mqtt_max_value: 100, mqtt_audio_level_source: {endpoint_id: 'fixture-hdmi', display_name: 'HDMI'}};
  await context.advanceRouteWizard();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].method, 'route.save');
  assert.equal(requests[0].args.values.input_id, '');
  assert.equal(requests[0].args.values.mqtt_profile_id, 'home');
  assert.equal(requests[0].args.values.mqtt_audio_level_source.endpoint_id, 'fixture-hdmi');
  assert.equal(requests[0].args.values.output_parameters.endpoint, 'fixture');
}
main().then(() => console.log('Optional route MQTT wizard preserves None input and output settings.'));
