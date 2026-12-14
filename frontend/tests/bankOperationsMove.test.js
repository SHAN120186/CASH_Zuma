import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {compileComponent, mount, settle, find, text} from './helpers/mountVue.js';
import {TEMPLATES, moveBody, moveOptions, itemText, canSubmitMove, linkBasis, unlinkedReason, linkKind} from '../src/bankOperationsMove.js';
import {tx, setLang, lang} from '../src/i18n/index.js';

// 2.41.0: «Перенести операции на другой банк». Счета, суммы и номера вымышлены.
const component = await compileComponent(new URL('../src/BankOperationsMove.vue', import.meta.url));
const accounts = [
  {id: 1, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Old synthetic bank', opening_date: '2026-01-01', hidden_from_list: true},
  {id: 2, company_id: 3, kind: 'bank', currency: 'UZS', name: 'New synthetic bank', opening_date: '2026-09-01', hidden_from_list: false},
  {id: 3, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Second old bank', opening_date: '2026-01-01', hidden_from_list: true},
  {id: 4, company_id: 3, kind: 'bank', currency: 'USD', name: 'Synthetic USD bank', opening_date: '2026-01-01', hidden_from_list: false},
  {id: 6, company_id: 3, kind: 'cash', currency: 'UZS', name: 'Synthetic cash', opening_date: '2026-01-01', hidden_from_list: false},
];
const funds = (available, short = false) => ({as_of: '2026-10-30', actual: available, reserved: '0.00', bank_pending_debits: '0.00', available, short});
const review = {
  from_account: {id: 1, name: 'Old synthetic bank', currency: 'UZS', company_id: 3, opening: '1000.00', opening_date: '2026-01-01'},
  to_account: {id: 2, name: 'New synthetic bank', currency: 'UZS', company_id: 3, opening: '0.00', opening_date: '2026-09-01'},
  cutoff: '2026-10-05', check_date: '2026-10-20', carry: {date: '2026-10-05', amount: '1200000.00', rule: 'keeps_october'}, repeat: null,
  moves: {ledger: {count: 5, by_kind: {in: 2, out: 3}, unallocated_debits: 1, reversed_pairs: 0, deleted_pairs: 0,
    first_date: '2026-10-06', last_date: '2026-10-19'}, paid_requests: [{id: 9, number: 'CF-00009', amount: '600.00', status: 'paid'}],
    receipts: [], cash_fundings: [], conversions: [], lines: 6, statements: 2,
    approved_requests: [{id: 42, number: 'CF-00042', amount: '600.00', due_date: '2026-10-30', link_ledger_ids: [77]}]},
  kept_in_place: [], binding: {numbers: ['20208000900000000001'], moved_numbers: ['20208000900000000001'], handover_numbers: []},
  warnings: [{code: 'pending_credits', template: TEMPLATES.pending_credits, text: 'server text',
    params: {cutoff: '05.10.2026', count: '1', amount: '20.00', currency: 'UZS'}, items: []}],
  blockers: [], nothing: false, checked: true, can_commit: true, token: 'a'.repeat(64), new_expenses: 0,
  funds: {before: funds('0.00'), after: funds('1149190.00')},
  statements: [{id: 7, filename: 'synthetic.xlsx', period_from: '2026-10-06', period_to: '2026-10-19', status: 'committed', account_id: 2,
    account_number: '20208000900000000001', lines: 6, moved: true, acknowledged: false,
    before: {opening_matches: true, closing_matches: true, partial_allowed: true, complete: false},
    after: {opening_matches: true, closing_matches: true, partial_allowed: true, complete: false}}],
  balances: {source: {end_before_cutoff: '1200000.00', after_from_carry_date: '0.00'},
    target: {check_before: '0.00', check_after: '1149790.00', today_before: '0.00', today_after: '1149790.00'}},
  bank_check: {date: '2026-10-20', bank: '1149840.00', ledger: '1149790.00', pending: {count: 1, net: '50.00', old_card: {count: 0, net: '0.00'}},
    statement: '1149840.00', statement_batch_ids: [7], difference: '0.00', matches: true, ledger_equals_bank: false},
  review_statements: [],
};
const result = {moved: {ledger: 5, statements: 1, lines: 6, paid_requests: 1, approved_requests: 1, receipts: 0},
  from_account: review.from_account, to_account: review.to_account, carry: review.carry, carry_ledger_id: 99,
  balances: review.balances, bank_check: review.bank_check, funds: review.funds, approved_requests: [], review_statements: [],
  next_step: 'close_paid'};
const reason = 'Выписки нового банка загружены на старую карточку';
const body = call => JSON.parse(call.options.body);
const button = (root, label) => find(root, node => node.tag === 'button' && text(node).trim() === label);

async function filled(api, props = {}) {
  const view = mount(component, {api, accounts, companyId: 3, canMove: true, ...props});
  await settle();
  view.state.start(1);
  await settle();
  Object.assign(view.state.form, {cutoff: '2026-10-05', check_date: '2026-10-20', bank_balance: '1 149 840.00'});
  await settle();
  return view;
}

test('every blocker template is the server template of the same code', () => {
  const source = readFileSync(new URL('../../app/bank_account_move.py', import.meta.url), 'utf8');
  const server = {};
  for (const match of source.matchAll(/_item\('([a-z_]+)', ((?:'[^'\n]*'\s*)+)/g)) {
    server[match[1]] = [...match[2].matchAll(/'([^'\n]*)'/g)].map(part => part[1]).join('');
  }
  for (const [code, template] of Object.entries(TEMPLATES)) assert.equal(server[code], template, code);
  for (const code of Object.keys(server)) assert.ok(code in TEMPLATES, `no interface template for ${code}`);
});

test('the request body carries the typed dates and the exact bank figure', () => {
  assert.deepEqual(moveBody({from_account_id: 1, to_account_id: 2, cutoff: '2026-10-05', check_date: '2026-10-20',
    bank_balance: '123 456 789.00', accept: true}), {from_account_id: 1, to_account_id: 2, cutoff: '2026-10-05',
    check_date: '2026-10-20', bank_balance: '123456789.00', accept_old_statement_breaks: true, keep_balance: false, link_statement: false, align_target_opening: false, delete_source_drafts: false});
  assert.equal(moveBody({bank_balance: '1,50'}).accept_old_statement_breaks, false);
  assert.equal(moveBody({bank_balance: '1,50'}).keep_balance, false);
  assert.equal(moveBody({bank_balance: '1,50', keep: true}).keep_balance, true);
  assert.equal(moveBody({bank_balance: '1,50', keep: 'yes'}).keep_balance, false, 'only an explicit tick');
  assert.equal(moveBody({bank_balance: '1,50'}).bank_balance, '1.50');
  const ok = {busy: false, uncertain: false, review, reason, confirmed: true};
  assert.equal(canSubmitMove(ok), true);
  for (const change of [{busy: true}, {uncertain: true}, {confirmed: false}, {reason: 'коротко'},
    {review: {...review, can_commit: false}}, {review: {...review, token: null}}, {review: null}]) {
    assert.equal(canSubmitMove({...ok, ...change}), false, JSON.stringify(Object.keys(change)));
  }
});

test('hidden without the right or without an old bank card', async t => {
  const none = mount(component, {api: async () => assert.fail('no request'), accounts, companyId: 3, canMove: false});
  t.after(none.unmount);
  const visibleOnly = mount(component, {api: async () => assert.fail('no request'), accounts: accounts.filter(a => !a.hidden_from_list),
    companyId: 3, canMove: true});
  t.after(visibleOnly.unmount);
  await settle();
  assert.equal(text(none.container), '');
  assert.equal(text(visibleOnly.container), '');
  assert.equal(await none.state.openOperationsMove(1), false);
});

test('preview, reason and tick, then one signed commit; the success points to closing paid requests', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const calls = [], changed = [];
  let finish;
  const api = (url, options) => {
    calls.push({url, options});
    if (url.endsWith('/preview')) return Promise.resolve(review);
    return new Promise(resolve => {finish = resolve;});
  };
  const view = await filled(api, {onChanged: value => changed.push(value)});
  t.after(view.unmount);
  assert.deepEqual(view.state.sources.map(a => a.id), [1, 3]);
  assert.deepEqual(view.state.targets.map(a => a.id), [2]);
  assert.equal(view.state.form.to_account_id, 2);
  await view.state.check();
  await settle();
  assert.equal(calls[0].url, '/api/ledger/bank-move/preview');
  assert.deepEqual(body(calls[0]), {from_account_id: 1, to_account_id: 2, cutoff: '2026-10-05', check_date: '2026-10-20',
    bank_balance: '1149840.00', accept_old_statement_breaks: false, keep_balance: false, link_statement: false, align_target_opening: false,
    delete_source_drafts: false});
  const page = text(view.container);
  assert.match(page, /Операций: 5/);
  assert.match(page, /Выписок: 2, строк: 6/, 'every moved statement is counted, not only the reconciled ones');
  assert.match(page, /Новых расходов: 0/);
  assert.match(page, /Сверка с банком на конец 20\.10\.2026/);
  assert.match(page, /Сходится с банком\./);
  assert.match(page, /Учёт совпадёт с банком, когда непроведённые строки выписок будут проведены\./);
  assert.match(page, /CF-00042: списание уже учтено выпиской \(операция № 77\)/);
  assert.match(page, /В выписках старого банка до 05\.10\.2026 не учтены поступления: 1 на 20 UZS/);
  assert.match(page, /Дата — сам день переноса/);

  await view.state.commit();
  assert.equal(calls.length, 1, 'a reason and the tick are required');
  view.state.reason = reason;
  await view.state.commit();
  assert.equal(calls.length, 1, 'the tick is required');
  view.state.confirmed = true;
  await settle();
  const first = view.state.commit();
  await view.state.commit();
  assert.equal(calls.filter(call => call.url.endsWith('/commit')).length, 1, 'a double click sends one commit');
  const sent = calls.find(call => call.url.endsWith('/commit'));
  assert.equal(sent.url, '/api/ledger/bank-move/commit');
  assert.deepEqual(body(sent), {from_account_id: 1, to_account_id: 2, cutoff: '2026-10-05', check_date: '2026-10-20',
    bank_balance: '1149840.00', accept_old_statement_breaks: false, keep_balance: false, link_statement: false, align_target_opening: false,
    delete_source_drafts: false, token: review.token, reason, confirm: true});
  finish(result);
  await first;
  await settle();
  assert.equal(changed.length, 1);
  assert.match(text(view.container), /Операции перенесены на «New synthetic bank»: операций 5, выписок 1\./);
  assert.match(text(view.container), /Закрыть оплаченные по выпискам/);
  assert.match(text(view.container), /Остаток 1\s200\s000 UZS перенесён датой 05\.10\.2026\./, 'the notice shows dd.mm.yyyy');
  assert.equal(view.state.open, false);
});

test('blockers keep the commit closed; a conflict acknowledgement re-runs the check', async t => {
  const calls = [];
  const conflict = {code: 'carry_conflict', template: TEMPLATES.carry_conflict, text: 'server text', items: [5],
    params: {id: '5', date: '04.10.2026', cutoff: '05.10.2026'}};
  const api = async (url, options) => {
    calls.push({url, options});
    return body({options}).accept_old_statement_breaks ? review
      : {...review, blockers: [conflict], can_commit: false, token: null};
  };
  const view = await filled(api);
  t.after(view.unmount);
  await view.state.check();
  await settle();
  assert.match(text(find(view.container, node => node.props?.role === 'alert')), /Выписка старого банка № 5 заканчивается 04\.10\.2026/);
  assert.equal(button(view.container, 'Перенести операции'), undefined);
  view.state.reason = reason;
  view.state.confirmed = true;
  await view.state.commit();
  assert.equal(calls.filter(call => call.url.endsWith('/commit')).length, 0);
  await view.state.acknowledge(true);
  await settle();
  assert.equal(calls.length, 2);
  assert.equal(body(calls[1]).accept_old_statement_breaks, true);
  assert.equal(view.state.review.can_commit, true);
  assert.equal(view.state.reason, '', 'a fresh check needs a fresh reason');
});

test('a refused commit resets the check; a lost reply locks until a new check', async t => {
  let mode = 'refuse', commits = 0;
  const api = async url => {
    if (url.endsWith('/preview')) return review;
    commits++;
    if (mode === 'refuse') throw Object.assign(Error('Операции или счета изменились. Проверьте перенос заново.'), {status: 409});
    throw Error('network');
  };
  const view = await filled(api);
  t.after(view.unmount);
  await view.state.check();
  view.state.reason = reason;
  view.state.confirmed = true;
  await view.state.commit();
  await settle();
  assert.equal(view.state.review, null);
  assert.match(text(view.container), /Операции или счета изменились/);
  mode = 'lost';
  await view.state.check();
  view.state.reason = reason;
  view.state.confirmed = true;
  await view.state.commit();
  await settle();
  assert.equal(view.state.uncertain, true);
  assert.match(text(view.container), /Ответ о переносе не получен/);
  view.state.reason = reason;
  view.state.confirmed = true;
  await view.state.commit();
  assert.equal(commits, 2, 'no second commit before a new check');
  await view.state.check();
  assert.equal(view.state.uncertain, false);
});

test('a company switch drops a late preview reply', async t => {
  let finish;
  const api = () => new Promise(resolve => {finish = resolve;});
  const view = await filled(api);
  t.after(view.unmount);
  const pending = view.state.check();
  await settle();
  view.app._instance.props.companyId = 4;
  await settle();
  finish(review);
  await pending;
  await settle();
  assert.equal(view.state.review, null);
  assert.equal(view.state.open, false);
  assert.equal(view.state.busy, false);
});

test('the hidden card shortcut opens the form on its old bank', async t => {
  const view = mount(component, {api: async () => review, accounts, companyId: 3, canMove: true});
  t.after(view.unmount);
  await settle();
  assert.equal(await view.state.openOperationsMove(3), true);
  await settle();
  assert.equal(view.state.open, true);
  assert.equal(view.state.form.from_account_id, 3);
  assert.deepEqual(view.state.targets.map(a => a.id), [2]);
});

test('blocker texts follow the interface language', () => {
  const previous = lang.value;
  try {
    setLang('uz');
    const item = {code: 'bank_check', template: TEMPLATES.bank_check, text: 'x',
      params: {date: '20.10.2026', expected: '10.00', bank: '12.00', difference: '2.00', currency: 'UZS'}};
    assert.match(itemText(item, tx), /^Yangi bankning 20\.10\.2026 kun oxiridagi hisob qoldig‘i/);
    const request = {code: 'request', template: TEMPLATES.request, params: {number: 'CF-00042', reasons: 'x'},
      reasons: ['Заявка уже на другом счёте.']};
    assert.equal(itemText(request, tx), 'CF-00042 ariza o‘tkazilmaydi: Ariza allaqachon boshqa hisobda.');
    assert.equal(itemText({code: 'reservations', template: 'Synthetic server text', params: {}}, tx), 'Synthetic server text');
    assert.match(tx('С 05.10.2026 выписки этого счёта ведутся на «New synthetic bank».'), /^05\.10\.2026 dan boshlab/);
  } finally {setLang(previous);}
});

test('the form sits inside the extra tools on «Операции», and the hidden card links to it', () => {
  const statements = readFileSync(new URL('../src/BankStatements.vue', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const app = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  assert.ok(statements.indexOf('<BankOperationsMove') > 0);
  assert.ok(statements.indexOf('<BankOperationsMove') > statements.indexOf('ref="moreTools"'));
  assert.match(statements, /defineExpose\(\{openPaymentSource, openOperationsMove, openTools\}\)/);
  assert.match(app, /:can-move-operations="canMoveOperations"/);
  assert.match(app, /canMoveOperations=computed\(\(\)=>\(has\('approve'\)&&has\('request_edit'\)\)\|\|has\('pay_bank'\)\)/);
  assert.match(app, /a\.hidden_from_list&&a\.kind==='bank'[^>]*@click="openOperationsMove\(a\)"/);
});

// Проверка 2.41.0: ярлык из «Ждут переноса операций» называет и старый, и новый банк.
test('a stuck item opens the move on the new bank it names; reloading the accounts keeps the choice', async t => {
  // /api/bootstrap orders accounts by name, so another visible bank of the same currency comes first.
  const named = [{id: 5, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Alpha synthetic bank', opening_date: '2026-01-01',
    hidden_from_list: false}, ...accounts];
  const view = mount(component, {api: async () => review, accounts: named, companyId: 3, canMove: true});
  t.after(view.unmount);
  await settle();
  assert.equal(await view.state.openOperationsMove(1, 2), true);
  await settle();
  assert.deepEqual(view.state.targets.map(a => a.id), [5, 2]);
  assert.equal(view.state.form.to_account_id, 2, 'the bank of the request, not the first visible bank');
  assert.equal(await view.state.openOperationsMove(1, 4), true, 'a target in another currency is not a valid choice');
  await settle();
  assert.equal(view.state.form.to_account_id, 5);
  assert.equal(await view.state.openOperationsMove(1, 2), true);
  await settle();
  Object.assign(view.state.form, {cutoff: '2026-10-05', check_date: '2026-10-20', bank_balance: '1 149 840.00'});
  await settle();
  await view.state.check();
  await settle();
  assert.ok(view.state.review);
  // «Операции» reload boot.accounts after a statement change: the list is empty for a moment.
  view.app._instance.props.accounts = [];
  await settle();
  view.app._instance.props.accounts = named.map(a => ({...a}));
  await settle();
  assert.equal(view.state.form.from_account_id, 1);
  assert.equal(view.state.form.to_account_id, 2, 'the chosen new bank survives a temporarily empty list');
  assert.ok(view.state.review, 'the check stays: nothing in the form changed');
});

test('a card not yet hidden in the loaded accounts does not open another old bank', async t => {
  // Card 1 was just hidden on «Банк и касса», but boot.accounts still has the old flag; card 3 is another old bank.
  const stale = accounts.map(a => a.id === 1 ? {...a, hidden_from_list: false} : a);
  const view = mount(component, {api: async () => assert.fail('no request'), accounts: stale, companyId: 3, canMove: true});
  t.after(view.unmount);
  await settle();
  assert.equal(await view.state.openOperationsMove(1), false);
  await settle();
  assert.equal(view.state.open, false);
  assert.equal(view.state.form.from_account_id, null, 'the form does not fall back to another hidden bank');
  assert.match(text(view.container), /Обновите страницу: карточка старого банка ещё не скрыта в списке счетов\./);
  assert.equal(view.state.start(), true, 'the form button still opens the first old bank');
  assert.equal(view.state.form.from_account_id, 3);
  await settle();
  assert.doesNotMatch(text(view.container), /Обновите страницу/);

  const none = mount(component, {api: async () => assert.fail('no request'), accounts: stale.filter(a => a.id !== 3),
    companyId: 3, canMove: true});
  t.after(none.unmount);
  await settle();
  assert.equal(text(none.container), '');
  assert.equal(await none.state.openOperationsMove(1), false);
  await settle();
  assert.match(text(none.container), /Обновите страницу: карточка старого банка ещё не скрыта/, 'the notice is shown with no old bank listed');
});

test('when only the statement differs from the entered figure, the check shows that difference, not «Разница: 0»', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const statementOnly = {...review, can_commit: false, token: null,
    blockers: [{code: 'statement_check', template: TEMPLATES.statement_check, text: 'server text',
      params: {date: '20.10.2026', statement: '1149900.50', bank: '1149840.00', currency: 'UZS'}}],
    bank_check: {...review.bank_check, statement: '1149900.50', difference: '0.00', matches: false}};
  let answer = statementOnly;
  const view = await filled(async () => answer);
  t.after(view.unmount);
  await view.state.check();
  await settle();
  const check = () => text(find(view.container, node => node.tag === 'section' && node.props.class?.includes?.('ops-move-block')
    && /Сверка с банком/.test(text(node))));
  assert.match(check(), /По выписке 1\s149\s900,50 UZS, введено 1\s149\s840 UZS: разница 60,50 UZS/);
  assert.doesNotMatch(check(), /Разница: 0/);
  // A lower statement: the difference statement − entered is negative.
  answer = {...statementOnly, bank_check: {...statementOnly.bank_check, statement: '1149800.00'}};
  await view.state.check();
  await settle();
  assert.match(check(), /По выписке 1\s149\s800 UZS, введено 1\s149\s840 UZS: разница −40 UZS/);
  // The ledger differs from the bank too: the bank difference stays.
  answer = {...statementOnly, bank_check: {...statementOnly.bank_check, difference: '-10.00'}};
  await view.state.check();
  await settle();
  assert.match(check(), /Разница: −10 UZS/);
  assert.doesNotMatch(check(), /введено 1\s149\s840 UZS: разница/);
});

test('the stuck item passes both banks, StatementPaidRequests gets the move right, and hiding a card reloads the accounts', () => {
  const statements = readFileSync(new URL('../src/BankStatements.vue', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const app = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  assert.match(statements, /async function openOperationsMove\(sourceId, targetId = null\) \{\n\s*if \(moreTools\.value\) moreTools\.value\.open = true;\n\s*return await operationsMove\.value\?\.openOperationsMove\(sourceId, targetId\)/);
  const paid = statements.slice(statements.indexOf('<StatementPaidRequests'), statements.indexOf('/>', statements.indexOf('<StatementPaidRequests')));
  assert.match(paid, /:can-move="canMoveOperations"/);
  assert.match(paid, /@open-operations-move="openOperationsMove\(\$event\.from_account_id, \$event\.to_account_id\)"/);
  assert.match(app, /function openStuckMove\(e\)\{[^\n]*openOperationsMove\(\{id:e\.from_account_id\},e\.to_account_id\)/);
  assert.match(app, /async function openOperationsMove\(a,targetId=null\)\{[\s\S]*?bankStatementsPanel\.value\?\.openOperationsMove\(a\.id,targetId\);\n\}/);
  const appPaid = app.slice(app.indexOf('<StatementPaidRequests'), app.indexOf('/>', app.indexOf('<StatementPaidRequests')));
  assert.match(appPaid, /:can-move="canMoveOperations"/);
  const visibility = app.slice(app.indexOf('async function setCardVisibility'), app.indexOf('const listPageSize'));
  assert.ok(visibility.indexOf('await bootstrap()') > visibility.indexOf('card-visibility'), 'bootstrap after the visibility change');
  assert.ok(visibility.indexOf('await bootstrap()') < visibility.indexOf('await load()'), 'then the page reload');
});

// 2.41.1: косметика карточки после проверки в браузере.
test('money in server templates is shown like the other sums of the card; dates and counts stay as sent', () => {
  const previous = lang.value;
  try {
    setLang('ru');
    const check = {code: 'bank_check', template: TEMPLATES.bank_check, text: 'server text',
      params: {date: '05.11.2026', expected: '1149090.00', bank: '1149000.00', difference: '-90.00', currency: 'UZS'}};
    assert.match(itemText(check, tx), /^Остаток по учёту нового банка на конец 05\.11\.2026 с учётом непроведённых строк выписок — 1\s149\s090 UZS, а по банку — 1\s149\s000 UZS\. Разница −90 UZS\.$/);
    assert.doesNotMatch(itemText(check, tx), /\d\.\d{2} UZS|-\d/, 'no raw decimal strings and no ASCII minus');
    const statement = {code: 'statement_check', template: TEMPLATES.statement_check, text: 'server text',
      params: {date: '05.11.2026', statement: '1149090.00', bank: '1149000.00', currency: 'UZS'}};
    assert.match(itemText(statement, tx), /— 1\s149\s090 UZS, а введено 1\s149\s000 UZS\.$/);
    // Tiyin stay when they are not zero, and a currency other than UZS keeps two decimals.
    const usd = {code: 'negative_carry', template: TEMPLATES.negative_carry, params: {date: '04.10.2026', amount: '-1250.50', currency: 'USD'}};
    assert.match(itemText(usd, tx), /отрицательный: −1\s250,50 USD\./);
    const credits = {code: 'pending_credits', template: TEMPLATES.pending_credits,
      params: {cutoff: '05.10.2026', count: '2', amount: '0.00', currency: 'UZS'}};
    assert.equal(itemText(credits, tx), 'В выписках старого банка до 05.10.2026 не учтены поступления: 2 на 0 UZS. После их проведения повторите перенос.');
    // Ids and counts are not sums; without a currency in the params the card currency is used.
    const rows = {code: 'target_rows', template: TEMPLATES.target_rows, params: {date: '05.10.2026', count: '12'}};
    assert.match(itemText(rows, tx), /с 05\.10\.2026: 12\./);
    assert.match(itemText({code: 'unknown', template: 'Сумма {amount}', params: {amount: '1500.00'}}, tx, 'UZS'), /^Сумма 1\s500$/);
    setLang('uz');
    assert.match(itemText(check, tx), /1\s149\s090 UZS/);
    assert.match(itemText(check, tx), /−90 UZS/);
  } finally {setLang(previous);}
});

test('the card shows dates as dd.mm.yyyy and formatted sums in its blockers', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const refused = {...review, can_commit: false, token: null,
    kept_in_place: [{id: 31, date: '2026-10-07', amount: '15.00', reference: 'SYN-31'}],
    blockers: [{code: 'bank_check', template: TEMPLATES.bank_check, text: 'server text',
      params: {date: '20.10.2026', expected: '1149090.00', bank: '1149000.00', difference: '-90.00', currency: 'UZS'}}],
    bank_check: {...review.bank_check, bank: '1149000.00', ledger: '1149040.00', statement: null, difference: '-90.00', matches: false}};
  const view = await filled(async () => refused);
  t.after(view.unmount);
  await view.state.check();
  await settle();
  const page = text(view.container);
  assert.doesNotMatch(page, /\d{4}-\d{2}-\d{2}/, 'no ISO dates in the card');
  assert.match(page, /1\s200\s000 UZS переходит на «New synthetic bank» датой 05\.10\.2026\./);
  assert.match(page, /Даты операций: 06\.10\.2026 — 19\.10\.2026/);
  assert.match(page, /Операция № 31 от 07\.10\.2026: 15 UZS/);
  assert.match(page, /New synthetic bank · 20\.10\.2026/);
  assert.match(page, /Сверка с банком на конец 20\.10\.2026/);
  assert.match(page, /Доступно на новом счёте на 30\.10\.2026/);
  assert.match(page, /Выписка № 7 за 06\.10\.2026 — 19\.10\.2026/);
  const alert = text(find(view.container, node => node.props?.role === 'alert'));
  assert.match(alert, /— 1\s149\s090 UZS, а по банку — 1\s149\s000 UZS\. Разница −90 UZS\./);
  const block = find(view.container, node => node.tag === 'section' && String(node.props.class || '').includes('ops-move-block')
    && /Сверка с банком/.test(text(node)));
  assert.match(block.props.class, /\bbad\b/);
  assert.ok(find(block, node => node.tag === 'p' && node.props.class === 'error' && /Разница: −90 UZS/.test(text(node))));
});

test('a matching bank check is marked good, and the card has styles for both states and room under the top bar', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const view = await filled(async () => review);
  t.after(view.unmount);
  await view.state.check();
  await settle();
  const block = find(view.container, node => node.tag === 'section' && String(node.props.class || '').includes('ops-move-block')
    && /Сверка с банком/.test(text(node)));
  assert.match(block.props.class, /\bgood\b/);
  assert.ok(find(block, node => node.tag === 'p' && node.props.class === 'ops-move-good' && text(node) === 'Сходится с банком.'));
  const source = readFileSync(new URL('../src/BankOperationsMove.vue', import.meta.url), 'utf8');
  const style = source.slice(source.indexOf('<style scoped>'));
  assert.match(style, /\.ops-move\{[^}]*scroll-margin-top:72px/, 'scrollIntoView keeps the title below the 60px sticky top bar');
  assert.match(style, /\.ops-move-block\.good\{[^}]*var\(--good\)/);
  assert.match(style, /\.ops-move-block\.bad\{[^}]*var\(--bad\)/);
  assert.match(style, /\.ops-move-good\{[^}]*color:var\(--good\)/);
});

test('moved «Не распределено» debits point to closing paid requests after the move', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  let answer = {...review, moves: {...review.moves, ledger: {...review.moves.ledger, unallocated_debits: 3}}};
  const view = await filled(async () => answer);
  t.after(view.unmount);
  await view.state.check();
  await settle();
  const line = 'После переноса откройте «Закрыть оплаченные по выпискам»: списаний «Не распределено» среди переносимых — 3.';
  assert.ok(find(view.container, node => node.tag === 'p' && text(node) === line), 'one line with the count');
  setLang('uz');
  await settle();
  assert.match(text(view.container), /O‘tkazgandan keyin «Ko‘chirmalar bo‘yicha to‘langanlarni yopish»ni oching: .*— 3\./);
  setLang('ru');
  answer = {...review, moves: {...review.moves, ledger: {...review.moves.ledger, unallocated_debits: 0}}};
  await view.state.check();
  await settle();
  assert.doesNotMatch(text(view.container), /Не распределено/, 'no line without such debits');
});

// 2.41.2: «Не переносить остаток старого банка».
test('the keep-balance tick is off by default, goes into the preview and the commit, and shows the balance staying', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const kept = {...review, keep_balance: true, carry: {date: '2026-10-05', amount: '1200000.00', rule: 'stays'},
    balance_stays: {code: 'balance_stays', template: TEMPLATES.balance_stays, text: 'server text', items: [],
      params: {date: '04.10.2026', amount: '1200000.00', currency: 'UZS', account: 'Old synthetic bank'}},
    balances: {...review.balances, source: {end_before_cutoff: '1200000.00', after_from_carry_date: '1200000.00'}}};
  const calls = [];
  let finish;
  const api = (url, options) => {
    calls.push({url, options});
    if (url.endsWith('/preview')) return Promise.resolve(body({options}).keep_balance ? kept : review);
    return new Promise(resolve => {finish = resolve;});
  };
  const view = await filled(api);
  t.after(view.unmount);
  const label = 'Не переносить остаток старого банка (по выписке нового банка остаток на дату переноса другой)';
  assert.ok(find(view.container, node => node.tag === 'label' && text(node).trim() === label), 'the tick is in the form');
  assert.equal(view.state.form.keep, false, 'unchecked by default');
  await view.state.check();
  await settle();
  assert.equal(body(calls[0]).keep_balance, false);
  assert.match(text(view.container), /1\s200\s000 UZS переходит на «New synthetic bank» датой 05\.10\.2026\./);
  // Ticking it drops the earlier check: the mode is part of the signed check.
  view.state.form.keep = true;
  await settle();
  assert.equal(view.state.review, null);
  await view.state.check();
  await settle();
  assert.equal(body(calls[1]).keep_balance, true);
  const page = text(view.container);
  assert.match(page, /Остаток 1\s200\s000 UZS остаётся на «Old synthetic bank»\./);
  assert.doesNotMatch(page, /переходит на «New synthetic bank»/);
  assert.match(page, /Остаток не переносится: старый банк сохраняет остаток на конец дня перед датой переноса/);
  view.state.reason = reason;
  view.state.confirmed = true;
  await settle();
  const first = view.state.commit();
  await settle();
  const sent = calls.find(call => call.url.endsWith('/commit'));
  assert.deepEqual(body(sent), {from_account_id: 1, to_account_id: 2, cutoff: '2026-10-05', check_date: '2026-10-20',
    bank_balance: '1149840.00', accept_old_statement_breaks: false, keep_balance: true, link_statement: false, align_target_opening: false,
    delete_source_drafts: false, token: review.token, reason, confirm: true});
  finish({...result, keep_balance: true, carry: kept.carry, carry_ledger_id: null, balance_stays: kept.balance_stays});
  await first;
  await settle();
  const notice = text(view.container);
  assert.match(notice, /Остаток 1\s200\s000 UZS остаётся на «Old synthetic bank»\./);
  assert.doesNotMatch(notice, /перенесён датой/);
  // A new form starts unticked again.
  assert.equal(view.state.start(1), true);
  assert.equal(view.state.form.keep, false);
});

test('the keep-balance texts follow the interface language', () => {
  const previous = lang.value;
  try {
    setLang('uz');
    const stays = {code: 'balance_stays', template: TEMPLATES.balance_stays, text: 'server text',
      params: {date: '04.10.2026', amount: '1200000.00', currency: 'UZS', account: 'Old synthetic bank'}};
    assert.match(itemText(stays, tx), /^Eski bankning 04\.10\.2026 kun oxiridagi qoldig‘i — 1\s200\s000 UZS — «Old synthetic bank» hisobida qoladi: qoldiq o‘tkazilmaydi/);
    assert.equal(tx('Остаток {amount} остаётся на «{old}».', {amount: '5 UZS', old: 'Old synthetic bank'}),
      '5 UZS qoldiq «Old synthetic bank» hisobida qoladi.');
    assert.match(tx('Первый перенос операций этого банка проведён без переноса остатка. Повторный перенос — в том же режиме: '
      + 'отметьте «Не переносить остаток старого банка».'), /^Bu bank operatsiyalari birinchi marta qoldiqsiz/);
    for (const code of ['pending_credits_keep', 'target_opening_keep']) assert.doesNotMatch(tx(TEMPLATES[code]), /[А-Яа-яЁё]/, code);
  } finally {setLang(previous);}
});

test('a repeat without the balance that has nothing to move does not claim the old bank has no balance', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const empty = {...review, nothing: true, can_commit: false, token: null, keep_balance: true,
    carry: {date: '2026-10-05', amount: '1200000.00', rule: 'stays'},
    moves: {...review.moves, ledger: {...review.moves.ledger, count: 0}, statements: 0, approved_requests: []}};
  const view = await filled(() => Promise.resolve(empty));
  t.after(view.unmount);
  view.state.form.keep = true;
  await settle();
  await view.state.check();
  await settle();
  const page = text(view.container);
  assert.match(page, /Переносить нечего: операций, выписок и заявок старого банка с этой даты нет\. Его остаток остаётся на нём\./);
  assert.doesNotMatch(page, /заявок и остатка старого банка с этой даты нет/);
  assert.match(page, /Остаток 1\s200\s000 UZS остаётся на «Old synthetic bank»\./);
  setLang('uz');
  await settle();
  assert.match(text(view.container), /O‘tkazadigan narsa yo‘q: eski bankda bu sanadan boshlab operatsiyalar, ko‘chirmalar va arizalar yo‘q\. Uning qoldig‘i o‘zida qoladi\./);
});

// ---------------------------------------------------------------- 2.41.3
const options = {
  link_statement: {available: true, default: true, statement_ids: [7]},
  align_target_opening: {available: true, account: 'New synthetic bank', before: '15.00', after: '0.00', statement_id: 7,
    statement_date: '2026-10-05', statement_opening: '0.00', problem: null},
  delete_source_drafts: {available: true, count: 2, drafts: [
    {id: 11, filename: 'copy-1.xlsx', period_from: '2026-10-05', period_to: '2026-10-20', lines: 9},
    {id: 12, filename: 'copy-2.xlsx', period_from: '2026-10-05', period_to: '2026-10-12', lines: 4}]},
};
const linked = {
  count: 3, dates_changed: 2, funding: [], manual: 2, posted: [],
  items: [
    {ledger_id: 31, kind: 'out', amount: '600.00', number: 'CF-00031', reference: 'MANUAL-PAY-1', old_date: '2026-10-07',
      new_date: '2026-10-08', line_id: 501, line: 4, batch_id: 7, document_number: 'PP-601', counterparty: 'Supplier LLC',
      basis: 'date', status: 'manual_match'},
    {ledger_id: 32, kind: 'in', amount: '300.00', number: null, reference: 'PP-501', old_date: '2026-10-09',
      new_date: '2026-10-09', line_id: 502, line: 5, batch_id: 7, document_number: 'PP-501', counterparty: 'Buyer LLC',
      basis: 'document', status: 'income_matched'},
    {ledger_id: 33, kind: 'transfer', amount: '200.00', number: null, reference: 'MANUAL-CASH-1', old_date: '2026-10-10',
      new_date: '2026-10-11', line_id: 503, line: 6, batch_id: 7, document_number: 'PP-604', counterparty: 'Synthetic owner',
      basis: 'date', status: 'manual_transfer_match'}],
  unlinked_rows: [{ledger_id: 34, kind: 'in', amount: '100.00', date: '2026-10-12', reference: 'MANUAL-A',
    counterparty: 'Synthetic LLC', number: null, candidates: 2, reason: 'ambiguous'}],
  unlinked_lines: [{line_id: 504, batch_id: 7, line: 7, date: '2026-10-12', direction: 'in', amount: '100.00',
    document_number: 'PP-777', counterparty: 'Second Buyer LLC', candidates: 2}],
  totals: {unlinked_rows: 1, unlinked_lines: 1},
};
const opening = {account_id: 2, account: 'New synthetic bank', before: '15.00', after: '0.00', statement_id: 7,
  statement_date: '2026-10-05', statement_opening: '0.00'};
const drafts = options.delete_source_drafts.drafts;

test('the 2.41.3 helpers: the body flags, the ticks shown and the labels', () => {
  assert.deepEqual(moveOptions(null), {link: false, linkDefault: false, align: false, drop: false});
  assert.deepEqual(moveOptions(options), {link: true, linkDefault: true, align: true, drop: true});
  const none = {link_statement: {available: false, default: false}, align_target_opening: {available: false, problem: 'opening_rows'},
    delete_source_drafts: {available: false, count: 0}};
  assert.deepEqual(moveOptions(none), {link: false, linkDefault: false, align: false, drop: false});
  assert.deepEqual(moveOptions(none, {link: true, align: true, drop: true}), {link: true, linkDefault: false, align: true, drop: true},
    'a ticked box stays visible so it can be unticked');
  const sent = moveBody({bank_balance: '1', link: true, align: true, drop: true});
  assert.deepEqual([sent.link_statement, sent.align_target_opening, sent.delete_source_drafts], [true, true, true]);
  assert.deepEqual(Object.values((({link_statement, align_target_opening, delete_source_drafts}) =>
    ({link_statement, align_target_opening, delete_source_drafts}))(moveBody({bank_balance: '1', link: null, align: 'yes'}))),
  [false, false, false], 'only an explicit tick');
  assert.equal(linkBasis('cf_number', tx), 'по номеру CF');
  assert.equal(unlinkedReason('ambiguous', tx), 'нужно сопоставить вручную');
  assert.equal(linkKind('transfer', tx), 'Перевод');
  assert.equal(linkBasis('other', tx), '');
});

test('the ticks come with the check: linking is ticked by default and a changed tick needs a new check', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const calls = [];
  const blocked = {...review, checked: false, can_commit: false, token: null, options,
    blockers: [{code: 'draft_after_cutoff', template: TEMPLATES.draft_after_cutoff, text: 'server text', items: [],
      params: {id: '11', start: '05.10.2026', end: '20.10.2026', cutoff: '05.10.2026'}}]};
  const api = (url, options) => {
    calls.push({url, options});
    const sent = body({options});
    if (!sent.delete_source_drafts) return Promise.resolve(blocked);
    return Promise.resolve({...review, options, links: linked, opening_change: sent.align_target_opening ? opening : null,
      deleted_drafts: drafts, posted: []});
  };
  const view = await filled(api);
  t.after(view.unmount);
  const label = value => find(view.container, node => node.tag === 'label' && text(node).trim() === value);
  assert.ok(!label('Связать с выпиской нового банка'), 'no tick before the check finds a statement');
  await view.state.check();
  await settle();
  assert.equal(calls.length, 2, 'the default tick checks the move again');
  assert.deepEqual(calls.map(call => body(call).link_statement), [false, true]);
  assert.equal(view.state.form.link, true);
  assert.ok(label('Связать с выпиской нового банка'));
  assert.ok(label('Привести начальный остаток «New synthetic bank» к выписке: 15 UZS → 0 UZS'), text(view.container));
  assert.ok(label('Удалить черновики-копии выписки на старом банке: 2'));
  assert.equal(view.state.form.align, false, 'not ticked by default');
  assert.equal(view.state.form.drop, false, 'not ticked by default');
  // A tick only drops the old check (the dry run with the opening alignment posts lines and is slow): the button checks.
  view.state.setOption('drop', true);
  await settle();
  assert.equal(calls.length, 2, 'no dry run on a tick');
  assert.equal(view.state.review, null);
  assert.match(text(view.container), /Отметка изменена: проверьте перенос заново\./);
  view.state.setOption('align', true);
  await settle();
  assert.equal(calls.length, 2);
  await view.state.check();
  await settle();
  assert.equal(calls.length, 3);
  assert.deepEqual(body(calls[2]), {...body(calls[1]), align_target_opening: true, delete_source_drafts: true});
  assert.doesNotMatch(text(view.container), /Отметка изменена/);
  // An untick is kept: the next check does not tick it again.
  view.state.setOption('link', false);
  await view.state.check();
  await settle();
  assert.equal(calls.length, 4);
  assert.equal(body(calls[3]).link_statement, false);
  assert.equal(view.state.form.link, false);
  // Other dates are another statement and other drafts: the ticks are chosen again.
  view.state.form.check_date = '2026-10-19';
  await settle();
  assert.deepEqual([view.state.form.link, view.state.form.align, view.state.form.drop], [null, false, false]);
  assert.ok(!label('Связать с выпиской нового банка'));
});

test('the check shows the links with their dates, what is not linked, the opening change and the deleted copies', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const checked = {...review, options, links: linked, opening_change: opening, deleted_drafts: drafts, posted: []};
  const calls = [];
  let finish;
  const api = (url, request) => {
    calls.push({url, options: request});
    if (url.endsWith('/preview')) return Promise.resolve(checked);
    return new Promise(resolve => {finish = resolve;});
  };
  const view = await filled(api);
  t.after(view.unmount);
  await view.state.check();
  await settle();
  const page = text(view.container);
  assert.match(page, /Связь с выпиской нового банка/);
  assert.match(page, /Связано со строками выписки: 3, даты исправлены: 2\./);
  assert.match(page, /Списание CF-00031 · 600 UZS:\s+07\.10\.2026 → 08\.10\.2026\s+· строка 4 выписки № 7 · по сумме и дате/);
  assert.match(page, /Поступление операция № 32 · 300 UZS:\s+09\.10\.2026\s+· строка 5 выписки № 7 · по номеру документа/);
  assert.match(page, /Перевод операция № 33 · 200 UZS:\s+10\.10\.2026 → 11\.10\.2026/);
  assert.match(page, /Не связаны перенесённые операции: 1/);
  assert.match(page, /Поступление операция № 34 · 100 UZS · 12\.10\.2026 — нужно сопоставить вручную/);
  assert.match(page, /Строки выписки нового банка, которые нужно сопоставить вручную: 1/);
  assert.match(page, /Строка 7 выписки № 7 · 12\.10\.2026 · 100 UZS · Second Buyer LLC/);
  assert.match(page, /Начальный остаток «New synthetic bank»: 15 UZS → 0 UZS\./);
  assert.match(page, /По выписке № 7: остаток банка на начало 05\.10\.2026 — 0 UZS\./);
  assert.match(page, /Удаляются черновики-копии выписки на старом банке: 2/);
  assert.match(page, /Черновик № 11 за 05\.10\.2026 — 20\.10\.2026, строк: 9/);
  view.state.reason = reason;
  view.state.confirmed = true;
  await settle();
  const sent = view.state.commit();
  await settle();
  assert.equal(body(calls.find(call => call.url.endsWith('/commit'))).link_statement, true);
  finish({...result, links: {count: 3, dates_changed: 2}, opening_change: opening, deleted_drafts: drafts});
  await sent;
  await settle();
  const notice = text(view.container);
  assert.match(notice, /Связано со строками выписки: 3, даты исправлены: 2\./);
  assert.match(notice, /Начальный остаток «New synthetic bank»: 15 UZS → 0 UZS\./);
  assert.match(notice, /Удалено черновиков-копий: 2\./);
});

test('the check shows the new operations of the opening alignment, the released lines and why the opening stays', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const posted = [{batch_id: 7, period_from: '2026-10-05', period_to: '2026-10-20', posted: 3, linked: 1, debits: 1, credits: 2,
    incomes: 2, expenses: 0, fees: 1, interest: 0, credit_amount: '5300.00', debit_amount: '10.00'}];
  const released = {...linked, unlinked_lines: [], manual: 1, totals: {unlinked_rows: 1, unlinked_lines: 0, released_lines: 1},
    released_lines: [{line_id: 505, batch_id: 7, line: 8, date: '2026-10-13', direction: 'in', amount: '300.00',
      document_number: 'PP-778', counterparty: 'Other Buyer LLC'}]};
  const checked = {...review, options, links: released, opening_change: opening, deleted_drafts: [], posted,
    new_expenses: 1, new_incomes: 2};
  let finish;
  const api = url => url.endsWith('/preview') ? Promise.resolve(checked) : new Promise(resolve => {finish = resolve;});
  const view = await filled(api);
  t.after(view.unmount);
  const subtitle = () => text(find(view.container, node => node.tag === 'p' && node.props?.class === 'sub'));
  assert.equal(subtitle(), 'Операции, выписки и документы старого банка с выбранной даты перейдут на новый банк. Остаток старого '
    + 'банка на конец предыдущего дня перейдёт одной внутренней операцией. Начальные остатки счетов не меняются.');
  Object.assign(view.state.form, {keep: true, align: true});
  await settle();
  assert.equal(subtitle(), 'Операции, выписки и документы старого банка с выбранной даты перейдут на новый банк. Остаток старого '
    + 'банка остаётся на нём. Начальный остаток нового банка станет равным остатку его выписки на дату переноса.');
  await view.state.check();
  await settle();
  const page = text(view.container);
  assert.match(page, /Новых расходов: 1/);
  assert.match(page, /Новых поступлений: 2/);
  assert.match(page, /Новые операции по выписке нового банка/);
  assert.match(page, /Это новые операции учёта\./);
  assert.match(page, /Выписка № 7 за 05\.10\.2026 — 20\.10\.2026:\s+поступлений 2 на 5\s300 UZS; расходов 0, комиссий 1, процентов 0 на 10 UZS · связано с операциями: 1/);
  assert.match(page, /Строки, которые больше не повторяют ручные операции \(их операции связаны с другими строками\): 1\. Их проведёт «Повторная проверка выписки»\./);
  assert.match(page, /Строка 8 выписки № 7 · 13\.10\.2026 · 300 UZS · Other Buyer LLC/);
  assert.doesNotMatch(page, /которые нужно сопоставить вручную/);
  setLang('uz');
  await settle();
  assert.doesNotMatch(text(view.container), /[А-Яа-яЁё]/);
  setLang('ru');
  await settle();
  view.state.reason = reason;
  view.state.confirmed = true;
  await settle();
  const sent = view.state.commit();
  await settle();
  finish({...result, posted, new_expenses: 1, new_incomes: 2});
  await sent;
  await settle();
  assert.match(text(view.container), /Проведено строк выписки нового банка: поступлений 2, списаний 1\./);
});

test('the opening that cannot be aligned is explained without the tick', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const problem = {code: 'opening_rows', template: TEMPLATES.opening_rows, text: 'server text', items: [],
    params: {account: 'New synthetic bank', cutoff: '05.10.2026', count: '1'}};
  const refused = {...options, align_target_opening: {available: false, account: 'New synthetic bank', before: '15.00',
    after: null, problem: 'opening_rows', problem_item: problem}};
  const none = {...options, align_target_opening: {available: false, problem: 'opening_no_statement',
    problem_item: {...problem, code: 'opening_no_statement', template: TEMPLATES.opening_no_statement}}};
  let answer = refused;
  const view = await filled(() => Promise.resolve({...review, options: answer, posted: []}));
  t.after(view.unmount);
  await view.state.check();
  await settle();
  assert.equal(view.state.shown.align, false);
  assert.match(text(view.container), /Начальный остаток «New synthetic bank» не меняется: на новом банке есть операции до 05\.10\.2026: 1\./);
  setLang('uz');
  await settle();
  assert.match(text(view.container), /«New synthetic bank» boshlang‘ich qoldig‘i o‘zgarmaydi/);
  setLang('ru');
  answer = none;
  await view.state.check();
  await settle();
  assert.doesNotMatch(text(view.container), /не к чему привести/, 'no statement: nothing to explain');
});

test('the 2.41.3 texts translate, the guard reasons of statement lines included', () => {
  const previous = lang.value;
  try {
    setLang('uz');
    for (const code of ['opening_no_statement', 'opening_rows', 'opening_statements', 'opening_late', 'opening_ambiguous', 'link_month']) {
      assert.doesNotMatch(tx(TEMPLATES[code]), /[А-Яа-яЁё]/, code);
    }
    assert.equal(tx('Это списание уже внесено вручную на «Old synthetic bank» 07.10.2026 по заявке CF-00031: строка оставлена на проверке, чтобы не учесть его дважды.'),
      'Bu yechib olish «Old synthetic bank» hisobiga 07.10.2026 sanada CF-00031 ariza bo‘yicha qo‘lda kiritilgan: ikki marta hisobga olinmasligi uchun satr tekshiruvda qoldirildi.');
    for (const reason of ['Это списание уже внесено вручную на «Old synthetic bank» 07.10.2026: строка оставлена на проверке, чтобы не учесть его дважды.',
      'Это поступление уже внесено вручную на «Old synthetic bank» 07.10.2026: строка оставлена на проверке, чтобы не учесть его дважды.',
      'Этот перевод уже внесён вручную на «Old synthetic bank» 07.10.2026: строка оставлена на проверке, чтобы не учесть его дважды.']) {
      const translated = tx(reason);
      assert.match(translated, /«Old synthetic bank» hisobiga 07\.10\.2026 sanada qo‘lda kiritilgan/, reason);
      assert.doesNotMatch(translated, /[А-Яа-яЁё]/, reason);
    }
    // A long card name is shortened by the server (at most 40 characters, «…»): the stored reason is never cut.
    const long = 'Старый банк синтетический с очень длинн…';
    assert.match(tx(`Это поступление уже внесено вручную на «${long}» 07.10.2026: строка оставлена на проверке, чтобы не учесть его дважды.`),
      /^Bu tushum «Старый банк синтетический с очень длинн…» hisobiga 07\.10\.2026 sanada qo‘lda kiritilgan/);
    assert.doesNotMatch(tx('Ручная операция, которую повторяла строка, связана при переносе с другой строкой выписки: проведите строку повторной проверкой выписки.'),
      /[А-Яа-яЁё]/);
  } finally {setLang(previous);}
});
