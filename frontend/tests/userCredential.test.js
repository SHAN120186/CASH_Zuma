import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, text} from './helpers/mountVue.js';

const component = await compileComponent(new URL('../src/admin/AdminCenter.vue', import.meta.url));
const staff = {id:7, username:'example.worker', name:'Synthetic worker', active:true, state:'ok',
  state_label:'Действует', assignments:[], sessions:0, history:[], credential_state:'stored'};
const response = {user:staff, temporary_password:'Synthetic-Temporary-Only'};
const meta = {companies:[{id:2,name:'A'},{id:3,name:'B'}], company_roles:[], holding_roles:[],
  states:{ok:'Действует'}, credential_vault_enabled:true};

async function setup(t, reply = () => response) {
  t.mock.timers.enable({apis:['setTimeout']});
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const events = {}, writes = [];
  globalThis.document = {hidden:false, activeElement:null,
    addEventListener(key, fn) {events[key] = fn;},
    removeEventListener(key, fn) {if (events[key] === fn) delete events[key];}};
  const view = mount(component, {currentUserId:99, api:async (url, options) => {
    if (options) writes.push(url);
    if (url === '/api/admin/users') return [staff];
    if (url === '/api/admin/meta') return meta;
    if (url === '/api/admin/users/7') return staff;
    if (url === '/api/admin/users/7/password') return reply();
    throw Error('Unexpected request: ' + url);
  }});
  t.after(() => {
    view.unmount();
    if (previous) Object.defineProperty(globalThis, 'document', previous);
    else delete globalThis.document;
  });
  await settle();
  await view.state.resetFromDirectory(staff);
  await settle();
  view.state.form.reason = 'Synthetic lost access';
  return {...view, events, writes};
}

test('even a legacy card offers no existing password actions and reset is never automatic', async t => {
  const view = await setup(t);
  assert.doesNotMatch(text(view.container), /Показать пароль|Сохранить известный пароль|Действующий пароль сохранён/);
  assert.match(text(view.container), /24 часа/);
  assert.deepEqual(view.writes, []);
  await view.state.submit();
  assert.deepEqual(view.writes, ['/api/admin/users/7/password']);
  assert.match(text(view.container), /Synthetic-Temporary-Only/);
  t.mock.timers.tick(59_999);
  assert.equal(view.state.secret.password, response.temporary_password);
  t.mock.timers.tick(1);
  await settle();
  assert.equal(view.state.secret, null);
  assert.doesNotMatch(text(view.container), /Synthetic-Temporary-Only/);
});

test('leaving a tab immediately clears a visible temporary password', async t => {
  const view = await setup(t);
  await view.state.submit();
  assert.ok(view.state.secret);
  document.hidden = true;
  view.events.visibilitychange();
  assert.equal(view.state.secret, null);
});

for (const action of ['company', 'tab']) {
  test('late reset after switching ' + action + ' cannot redisplay a secret or submit twice', async t => {
    let finish;
    const view = await setup(t, () => new Promise(resolve => {finish = resolve;}));
    const pending = view.state.submit();
    await view.state.submit();
    if (action === 'company') view.state.directoryCompanyId = 3;
    else {
      document.hidden = true;
      view.events.visibilitychange();
      document.hidden = false;
    }
    await settle();
    finish(response);
    await pending;
    await settle();
    assert.equal(view.writes.length, 1);
    if (action === 'tab') assert.match(text(view.container), /повторите сброс/);
    assert.equal(view.state.secret, null);
    assert.doesNotMatch(text(view.container), /Synthetic-Temporary-Only/);
  });
}
