import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle} from './helpers/mountVue.js';

const component = await compileComponent(new URL('../src/BankPaymentDate.vue', import.meta.url));
const preview = {expected:'token', payee:'Supplier', amount:'5.00', currency:'UZS', approval:'2026-11-10',
  old_date:'2026-11-13', bank_date:'2026-11-12'};

test('payment date lookup keeps company, year and sequence intact in both steps', async t => {
  const calls = [];
  const view = mount(component, {batchId:7, api:async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    return preview;
  }});
  t.after(view.unmount);
  view.state.doc = ' 778 ';
  for (const value of ['CF-2026-1', 'CF-U-2026-', 'CF-U-2026-00001 x', 'CF-00000', '0', '12345678901234567890']) {
    view.state.number = value;
    await settle();
    await view.state.submit(false);
  }
  assert.deepEqual(calls, []);
  for (const [input, key] of [[' cf-uy-2027-00001 ', {request_number:'CF-UY-2027-00001'}],
                              ['CF-00042', {request_number:'CF-00042'}], ['42', {request_id:42}]]) {
    view.state.number = input;
    await settle();
    await view.state.submit(true);
    assert.equal(calls.length, 0);
    await view.state.submit(false);
    await settle();
    await view.state.submit(true);
    assert.deepEqual(calls.splice(0), [
      ['/api/bank-statements/7/payment-date/preview', {...key, document_number:'778'}],
      ['/api/bank-statements/7/payment-date/confirm', {...key, document_number:'778', expected:'token'}],
    ]);
  }
});
