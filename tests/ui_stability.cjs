// Hardware-free regression: node tests/ui_stability.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8');
module.exports = (async () => {
  const notices = [], rendered = [];
  const context = {
    state: {page:'settings',language:'en',snapshot:{settings:{start_with_windows:false},routes:[]}},
    content:{setAttribute(){},childElementCount:1},
    showNotice:(...args)=>notices.push(args),
    nativeRequest:async()=>({}), pollSnapshot:async()=>{},
    sourceText:v=>v, safeText:v=>v, t:v=>v,
  };
  for (const name of ['Routes','Actions','Integrations','Appearance','Settings','Diagnostics','About']) {
    context['render'+name]=()=>rendered.push(name);
  }
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('function render() {'),source.indexOf('function renderError(')),context);
  vm.runInContext(source.slice(source.indexOf('async function execute('),source.indexOf('async function exportConfiguration(')),context);
  context.render();
  context.state.snapshot.routes=[{audio_level:80}]; context.render();
  assert.deepEqual(rendered,['Settings'],'Unrelated peaks must not rebuild settings');
  context.state.snapshot.settings.start_with_windows=true; context.render();
  assert.equal(rendered.length,2,'Changed settings still update');
  context.state.page='routes'; context.render(); context.render();
  assert.deepEqual(rendered.slice(-2),['Routes','Routes'],'Route live updates remain active');
  await context.execute('settings.save',{});
  assert.deepEqual(notices,[['']],'Successful commands must not insert a progress banner');
  context.nativeRequest=async()=>{throw new Error('Failure');};
  await context.execute('settings.save',{});
  assert.deepEqual(notices.at(-1),['Failure',true],'Failures remain visible');
  console.log('Stable page rendering and banner-free command feedback passed.');
})();
