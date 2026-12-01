<script setup>
// 2.41.0: «Перенести операции на другой банк». Выписки нового банка с даты переноса попали на старую
// (скрытую) карточку банка. Сервер переносит операции, выписки и документы с этой даты на новую карточку,
// остаток старого банка — одной внутренней операцией, и сверяет остаток нового банка на конец дня сверки с
// остатком банка, который вводит человек. Сначала проверка (пробный перенос без сохранения), затем перенос
// по подписанной проверке: если что-то изменилось, ничего не переносится. Здесь только форма и показ ответа.
// 2.41.2: отметка «Не переносить остаток старого банка» — операции переходят без внутренней операции остатка,
// остаток остаётся на старом банке (повторный перенос — в том же режиме, это проверяет сервер).
// 2.41.3: отметки «Связать с выпиской нового банка» (по умолчанию стоит, если подтверждённая выписка нового банка
// покрывает дни с даты переноса по день сверки), «Привести начальный остаток … к выписке» и «Удалить черновики-копии
// выписки на старом банке». Отметки и их итоги приходят с проверкой; каждая отметка проверяется заново.
// Проверка 2.41.3: смена отметки только снимает прежнюю проверку — пробный перенос (с отметкой «Привести начальный
// остаток» он проводит строки выписки и долог) запускает кнопка «Проверить перенос». Новые операции, которые проведёт
// приведение остатка, показываются до переноса; отказ в приведении остатка объясняется и без отметки.
import {ref, computed, watch, nextTick, onUnmounted} from 'vue';
import {tx, N_} from './i18n/index.js';
import {toCents, formatCents} from './overview/format.js';
import MoneyInput from './MoneyInput.vue';
import {bankTargets, hiddenBanks} from './requests/paymentAccount.js';
import {dateRu} from './requests/treasury.js';
import {moveBody, moveOptions, itemText, carryRule, canSubmitMove, linkBasis, unlinkedReason, linkKind} from './bankOperationsMove.js';

const props = defineProps({
  api: {type: Function, required: true},
  accounts: {type: Array, default: () => []},
  companyId: {type: Number, required: true},
  canMove: {type: Boolean, default: false},
  initialSource: {type: Number, default: null},
});
const emit = defineEmits(['changed']);
const open = ref(false), busy = ref(false), uncertain = ref(false), error = ref(''), notice = ref(''), review = ref(null);
const blankForm = () => ({from_account_id: null, to_account_id: null, cutoff: '', check_date: '', bank_balance: '', accept: false,
  keep: false, link: null, align: false, drop: false});
const form = ref(blankForm());
// Последние известные отметки 2.41.3: держатся, пока не изменились счета и даты (новая проверка их обновляет).
const options = ref(null);
const reason = ref(''), confirmed = ref(false), root = ref(null);
// Отметка изменилась после проверки: перенос нужно проверить заново кнопкой.
const stale = ref(false);
let generation = 0;

const sources = computed(() => hiddenBanks(props.accounts));
const source = computed(() => sources.value.find(a => a.id === form.value.from_account_id) || null);
const targets = computed(() => bankTargets(props.accounts, source.value));
const target = computed(() => targets.value.find(a => a.id === form.value.to_account_id) || null);
const currency = computed(() => review.value?.to_account?.currency || source.value?.currency || '');
const money = value => value === null || value === undefined ? '—' : `${formatCents(toCents(value), currency.value)} ${currency.value}`;
// Учёт с непроведёнными строками равен введённому остатку, а выписка нового банка — нет: показываем разницу выписки
// и введённого остатка (в тийинах), а не «Разница: 0».
const statementGap = computed(() => {
  const check = review.value?.bank_check;
  if (!check || check.matches || check.statement === null || check.statement === undefined || toCents(check.difference) !== 0) return null;
  const statement = toCents(check.statement), bank = toCents(check.bank);
  return statement === null || bank === null || statement === bank ? null : statement - bank;
});
const ready = computed(() => !!source.value && !!target.value && !!form.value.cutoff && !!form.value.check_date
  && String(form.value.bank_balance ?? '').trim() !== '');
const conflict = computed(() => (review.value?.blockers || []).find(item => item.code === 'carry_conflict') || null);
const canSubmit = computed(() => canSubmitMove({busy: busy.value, uncertain: uncertain.value, review: review.value,
  reason: reason.value, confirmed: confirmed.value}));
const moves = computed(() => review.value?.moves || {});
const kinds = {in: N_('Поступления'), out: N_('Расходы'), transfer: N_('Переводы')};
const shown = computed(() => moveOptions(options.value, form.value));
const alignOption = computed(() => options.value?.align_target_opening || {});
const draftOption = computed(() => options.value?.delete_source_drafts || {});
const links = computed(() => review.value?.links || null);
// Почему начальный остаток нельзя привести к выписке (без выписки нового банка отметка не нужна вовсе).
const alignProblem = computed(() => {
  const item = alignOption.value.problem_item;
  return !shown.value.align && item && (item.code !== 'opening_no_statement' || form.value.keep) ? item : null;
});
// Новые операции, которые проводит «Привести начальный остаток» (строки, не проведённые загрузкой из-за другого остатка).
const posted = computed(() => (review.value?.posted || []).filter(item => item.posted > 0));
const subtitle = computed(() => [tx('Операции, выписки и документы старого банка с выбранной даты перейдут на новый банк.'),
  form.value.keep ? tx('Остаток старого банка остаётся на нём.')
    : tx('Остаток старого банка на конец предыдущего дня перейдёт одной внутренней операцией.'),
  form.value.align ? tx('Начальный остаток нового банка станет равным остатку его выписки на дату переноса.')
    : tx('Начальные остатки счетов не меняются.')].join(' '));
const stateLabel = item => item ? (item.complete ? tx('сходится полностью') : item.opening_matches && item.closing_matches
  ? tx('сходится, есть непроведённые строки') : tx('не сходится')) : '—';

// Пока список счетов перезагружается (он на миг пуст), выбранный новый банк не меняется.
watch(targets, list => {
  if (list.length && !list.some(a => a.id === form.value.to_account_id)) form.value.to_account_id = list[0].id;
});
function resetReview() {generation++; review.value = null; reason.value = ''; confirmed.value = false; busy.value = false; stale.value = false;}
watch(() => [form.value.from_account_id, form.value.to_account_id, form.value.cutoff, form.value.check_date, form.value.bank_balance,
  form.value.keep], () => {resetReview(); form.value.accept = false; uncertain.value = false;});
// Другие счета или даты — другие выписки и черновики: отметки 2.41.3 выбираются заново.
watch(() => [form.value.from_account_id, form.value.to_account_id, form.value.cutoff, form.value.check_date], () => {
  options.value = null; form.value.link = null; form.value.align = false; form.value.drop = false;
});
function invalidate() {resetReview(); open.value = false; uncertain.value = false; error.value = ''; notice.value = '';}
watch(() => [props.companyId, props.canMove], invalidate);
onUnmounted(invalidate);

// sourceId и targetId приходят с карточки «Банк и касса» или из «Ждут переноса операций». Названный старый банк
// не подменяется другим скрытым банком: если его ещё нет среди скрытых, форма не открывается.
function start(sourceId = null, targetId = null) {
  if (!props.canMove) return false;
  const named = sourceId !== null && sourceId !== undefined;
  const chosen = named ? sources.value.find(a => a.id === sourceId)
    : sources.value.find(a => a.id === props.initialSource) || sources.value[0];
  if (!chosen) {
    if (named) notice.value = tx('Обновите страницу: карточка старого банка ещё не скрыта в списке счетов.');
    return false;
  }
  form.value = {...blankForm(), from_account_id: chosen.id};
  form.value.to_account_id = (targets.value.find(a => a.id === targetId) || targets.value[0])?.id ?? null;
  open.value = true; error.value = ''; notice.value = ''; uncertain.value = false; resetReview();
  return true;
}
// «Банк и касса» → карточка старого банка → «Перенести операции на другой банк».
async function openOperationsMove(sourceId, targetId = null) {
  const opened = start(sourceId, targetId);
  if (!opened && !notice.value) return false;
  await nextTick();
  root.value?.scrollIntoView?.({block: 'start'});
  return opened;
}
defineExpose({openOperationsMove});

async function check() {
  if (!props.canMove || !ready.value || busy.value) return;
  const current = ++generation, company = props.companyId;
  let again = false;
  busy.value = true; error.value = ''; review.value = null; reason.value = ''; confirmed.value = false;
  try {
    const result = await props.api('/api/ledger/bank-move/preview', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(moveBody(form.value))});
    if (current !== generation || company !== props.companyId) return;
    if (!Array.isArray(result?.blockers) || !Array.isArray(result.warnings)) throw Error(tx('Не удалось проверить перенос.'));
    review.value = result; uncertain.value = false; options.value = result.options || null;
    // «Связать с выпиской нового банка» стоит по умолчанию, когда выписка нового банка покрывает дни сверки.
    if (form.value.link === null) {
      form.value.link = moveOptions(result.options).linkDefault;
      if (form.value.link) {resetReview(); again = true;}
    }
  } catch (e) {
    if (current === generation) error.value = e.message || tx('Не удалось проверить перенос.');
  } finally {if (current === generation) busy.value = false;}
  if (again) await check();
}
// Отметка 2.41.3 меняет перенос: прежняя проверка снимается, новую запускает кнопка «Проверить перенос».
function setOption(name, value) {
  if (busy.value) return;
  form.value[name] = value === true;
  const checked = review.value !== null;
  resetReview();
  stale.value = checked;
}
// Согласие на то, что выписка старого банка перестанет сходиться: тот же перенос проверяется заново.
async function acknowledge(value) {
  if (busy.value) return;
  form.value.accept = value === true;
  resetReview();
  await check();
}
async function commit() {
  if (!canSubmit.value) return;
  const current = ++generation, company = props.companyId, token = review.value.token;
  busy.value = true; error.value = ''; notice.value = '';
  try {
    const result = await props.api('/api/ledger/bank-move/commit', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({...moveBody(form.value), token, reason: reason.value.trim(), confirm: true})});
    if (current !== generation || company !== props.companyId) return;
    if (!result?.moved || result.next_step !== 'close_paid') throw Error(tx('Не удалось подтвердить перенос.'));
    const balance = result.carry?.amount && result.carry.amount !== '0.00' ? result.carry : null;
    notice.value = [tx('Операции перенесены на «{account}»: операций {ledger}, выписок {statements}.', {
        account: result.to_account?.name || '', ledger: result.moved.ledger, statements: result.moved.statements}),
      !balance ? '' : result.keep_balance === true
        ? tx('Остаток {amount} остаётся на «{old}».', {amount: money(balance.amount), old: result.from_account?.name || ''})
        : tx('Остаток {amount} перенесён датой {date}.', {amount: money(balance.amount), date: dateRu(balance.date)}),
      result.links ? tx('Связано со строками выписки: {count}, даты исправлены: {dates}.', {count: result.links.count,
        dates: result.links.dates_changed}) : '',
      result.opening_change ? tx('Начальный остаток «{account}»: {before} → {after}.', {account: result.opening_change.account,
        before: money(result.opening_change.before), after: money(result.opening_change.after)}) : '',
      result.deleted_drafts?.length ? tx('Удалено черновиков-копий: {count}.', {count: result.deleted_drafts.length}) : '',
      result.new_incomes || result.new_expenses ? tx('Проведено строк выписки нового банка: поступлений {incomes}, списаний {expenses}.',
        {incomes: result.new_incomes ?? 0, expenses: result.new_expenses ?? 0}) : '',
      tx('Теперь закройте оплаченные заявки: «Закрыть оплаченные по выпискам».')].filter(Boolean).join(' ');
    review.value = null; open.value = false; reason.value = ''; confirmed.value = false;
    emit('changed', result);
  } catch (e) {
    if (current !== generation) return;
    review.value = null; confirmed.value = false;
    if (!Number.isInteger(e.status) || e.status >= 500) {
      uncertain.value = true;
      error.value = tx('Ответ о переносе не получен. Проверьте перенос заново перед повтором.');
    } else error.value = e.message || tx('Не удалось подтвердить перенос.');
  } finally {if (current === generation) busy.value = false;}
}
</script>

<template>
  <div v-if="canMove && (sources.length || notice)" ref="root" class="ops-move">
    <button v-if="sources.length && !open" type="button" class="secondary" @click="start()">{{ tx('Перенести операции на другой банк') }}</button>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <section v-if="open" class="card ops-move-card" :aria-label="tx('Перенести операции на другой банк')">
      <h3>{{ tx('Перенести операции на другой банк') }}</h3>
      <p class="sub">{{ subtitle }}</p>
      <div class="form-grid">
        <label>{{ tx('Старый банк') }}<select v-model="form.from_account_id" :disabled="busy">
          <option v-for="a in sources" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select></label>
        <label>{{ tx('Новый банк') }}<select v-model="form.to_account_id" :disabled="busy || !targets.length">
          <option v-for="a in targets" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select></label>
        <label>{{ tx('Операции с даты (включительно)') }}<input v-model="form.cutoff" type="date" required :disabled="busy"></label>
        <label>{{ tx('Сверить остаток на конец дня') }}<input v-model="form.check_date" type="date" required :min="form.cutoff || null" :disabled="busy"></label>
        <label>{{ tx('Остаток по банку на конец дня') }}<MoneyInput v-model="form.bank_balance" required :disabled="busy"/></label>
      </div>
      <label class="check"><input v-model="form.keep" type="checkbox" :disabled="busy">
        {{ tx('Не переносить остаток старого банка (по выписке нового банка остаток на дату переноса другой)') }}</label>
      <label v-if="shown.link" class="check"><input type="checkbox" :checked="form.link === true" :disabled="busy" @change="setOption('link', $event.target.checked)">
        {{ tx('Связать с выпиской нового банка') }}</label>
      <label v-if="shown.align" class="check"><input type="checkbox" :checked="form.align === true" :disabled="busy" @change="setOption('align', $event.target.checked)">
        {{ tx('Привести начальный остаток «{new}» к выписке: {old} → {new_value}', {new: alignOption.account || target?.name || '',
          old: money(alignOption.before), new_value: money(alignOption.after)}) }}</label>
      <p v-if="alignProblem" class="sub" role="note">{{ itemText(alignProblem, tx, currency) }}</p>
      <label v-if="shown.drop" class="check"><input type="checkbox" :checked="form.drop === true" :disabled="busy" @change="setOption('drop', $event.target.checked)">
        {{ tx('Удалить черновики-копии выписки на старом банке: {count}', {count: draftOption.count ?? 0}) }}</label>
      <p v-if="source && !targets.length" class="warning" role="status">{{ tx('Нет действующего банковского счёта в {currency} этой компании.', {currency: source.currency}) }}</p>
      <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="open = false">{{ tx('Закрыть') }}</button>
        <button type="button" :disabled="busy || !ready" @click="check">{{ busy && !review ? tx('Проверяем…') : tx('Проверить перенос') }}</button></div>
      <p v-if="stale && !review" class="notice" role="status">{{ tx('Отметка изменена: проверьте перенос заново.') }}</p>

      <template v-if="review">
        <div v-if="review.blockers.length" class="error" role="alert">
          <p><b>{{ tx('Перенос пока невозможен') }}</b></p>
          <ul><li v-for="(item, index) in review.blockers" :key="index">{{ itemText(item, tx, currency) }}</li></ul>
        </div>
        <label v-if="conflict || form.accept" class="check"><input type="checkbox" :checked="form.accept" :disabled="busy" @change="acknowledge($event.target.checked)">
          {{ tx('Согласен: выписка старого банка перестанет сходиться с учётом (карточка скрыта, оплат с неё нет)') }}</label>
        <p v-if="review.nothing" class="notice" role="status">{{ review.keep_balance === true
          ? tx('Переносить нечего: операций, выписок и заявок старого банка с этой даты нет. Его остаток остаётся на нём.')
          : tx('Переносить нечего: операций, выписок, заявок и остатка старого банка с этой даты нет.') }}</p>

        <section class="ops-move-block">
          <h4>{{ tx('Остаток старого банка') }}</h4>
          <p v-if="review.keep_balance && review.carry.rule === 'stays'">{{ tx('Остаток {amount} остаётся на «{old}».', {amount: money(review.carry.amount), old: review.from_account.name}) }}</p>
          <p v-else-if="!review.keep_balance && review.carry.rule !== 'none'">{{ tx('{amount} переходит на «{account}» датой {date}.', {amount: money(review.carry.amount), account: review.to_account.name, date: dateRu(review.carry.date)}) }}</p>
          <p class="sub">{{ carryRule(review.carry.rule, tx) }}</p>
        </section>

        <details v-if="review.checked" class="ops-move-block" open>
          <summary>{{ tx('Что переносится') }}</summary>
          <ul>
            <li>{{ tx('Операций: {count}', {count: moves.ledger?.count ?? 0}) }}<template v-for="(n, kind) in moves.ledger?.by_kind || {}" :key="kind"> · {{ tx(kinds[kind] || kind) }}: {{ n }}</template></li>
            <li v-if="moves.ledger?.first_date">{{ tx('Даты операций: {from} — {to}', {from: dateRu(moves.ledger.first_date), to: dateRu(moves.ledger.last_date)}) }}</li>
            <li>{{ tx('Выписок: {count}, строк: {lines}', {count: moves.statements ?? 0, lines: moves.lines ?? 0}) }}</li>
            <li>{{ tx('Оплаченных заявок: {count}', {count: moves.paid_requests?.length ?? 0}) }}</li>
            <li>{{ tx('Утверждённых неоплаченных заявок: {count}', {count: moves.approved_requests?.length ?? 0}) }}</li>
            <li>{{ tx('Полученных поступлений: {count}', {count: moves.receipts?.length ?? 0}) }}</li>
            <li v-if="moves.cash_fundings?.length || moves.conversions?.length">{{ tx('Получений наличных: {fundings}, конвертаций: {conversions}', {fundings: moves.cash_fundings?.length ?? 0, conversions: moves.conversions?.length ?? 0}) }}</li>
            <li>{{ tx('Новых расходов: {count}', {count: review.new_expenses ?? 0}) }}</li>
            <li>{{ tx('Новых поступлений: {count}', {count: review.new_incomes ?? 0}) }}</li>
          </ul>
          <ul v-if="moves.approved_requests?.some(r => r.link_ledger_ids?.length)" class="sub">
            <li v-for="r in moves.approved_requests.filter(r => r.link_ledger_ids?.length)" :key="r.id">{{ tx('{number}: списание уже учтено выпиской (операция № {ids}) — после переноса закройте заявку по выписке.', {number: r.number, ids: r.link_ledger_ids.join(', ')}) }}</li>
          </ul>
        </details>
        <section v-if="posted.length" class="ops-move-block warning" role="status" :aria-label="tx('Новые операции по выписке нового банка')">
          <h4>{{ tx('Новые операции по выписке нового банка') }}</h4>
          <p>{{ tx('Загрузка не провела эти строки из-за другого начального остатка; после его приведения перенос проведёт их по правилам загрузки. Это новые операции учёта.') }}</p>
          <ul><li v-for="item in posted" :key="item.batch_id">{{ tx('Выписка № {id} за {from} — {to}', {id: item.batch_id, from: dateRu(item.period_from), to: dateRu(item.period_to)}) }}:
            {{ tx('поступлений {incomes} на {credit}; расходов {expenses}, комиссий {fees}, процентов {interest} на {debit}', {incomes: item.incomes ?? 0,
              credit: money(item.credit_amount), expenses: item.expenses ?? 0, fees: item.fees ?? 0, interest: item.interest ?? 0,
              debit: money(item.debit_amount)}) }}<template v-if="item.linked"> · {{ tx('связано с операциями: {count}', {count: item.linked}) }}</template></li></ul>
        </section>
        <p v-if="moves.ledger?.unallocated_debits > 0" class="ops-move-next" role="note">{{ tx('После переноса откройте «Закрыть оплаченные по выпискам»: списаний «Не распределено» среди переносимых — {count}.', {count: moves.ledger.unallocated_debits}) }}</p>
        <section v-if="links" class="ops-move-block" :aria-label="tx('Связь с выпиской нового банка')">
          <h4>{{ tx('Связь с выпиской нового банка') }}</h4>
          <p>{{ tx('Связано со строками выписки: {count}, даты исправлены: {dates}.', {count: links.count, dates: links.dates_changed}) }}<template v-if="links.funding?.length"> {{ tx('Снятий наличных: {count}.', {count: links.funding.length}) }}</template></p>
          <details v-if="links.items?.length" class="ops-move-block">
            <summary>{{ tx('Связи: {count}', {count: links.count}) }}</summary>
            <ul><li v-for="item in links.items" :key="item.line_id">{{ linkKind(item.kind, tx) }} {{ item.number || tx('операция № {id}', {id: item.ledger_id}) }} · {{ money(item.amount) }}:
              {{ item.old_date === item.new_date ? dateRu(item.new_date) : tx('{old} → {new}', {old: dateRu(item.old_date), new: dateRu(item.new_date)}) }}
              · {{ tx('строка {line} выписки № {batch}', {line: item.line, batch: item.batch_id}) }} · {{ linkBasis(item.basis, tx) }}</li></ul>
          </details>
          <div v-if="review.confirmed_links?.length" class="notice" role="status">
            <p>{{ tx('Подтверждённые связи: {count}. Сумма строк банка равна сумме операций.', {count: review.confirmed_links.length}) }}</p>
            <ul><li v-for="item in review.confirmed_links" :key="item.number">{{ tx('Связь {number}: операции № {rows} — строки {lines} выписки № {batch}, {amount}', {number: item.number, rows: item.ledger_ids.join(', '), lines: item.lines.join(', '), batch: item.batch_id, amount: money(item.amount)}) }}<template v-if="item.amount_fix">. {{ tx('Сумма операции № {id} исправлена по банку: {old} → {new}', {id: item.amount_fix.ledger_id, old: money(item.amount_fix.old), new: money(item.amount_fix.new)}) }}</template></li></ul>
          </div>
          <div v-if="links.unlinked_rows?.length" class="warning" role="status">
            <p>{{ tx('Не связаны перенесённые операции: {count}', {count: links.totals?.unlinked_rows ?? links.unlinked_rows.length}) }}</p>
            <ul><li v-for="item in links.unlinked_rows" :key="item.ledger_id">{{ linkKind(item.kind, tx) }} {{ item.number || tx('операция № {id}', {id: item.ledger_id}) }} · {{ money(item.amount) }} · {{ dateRu(item.date) }} — {{ unlinkedReason(item.reason, tx) }}</li></ul>
          </div>
          <div v-if="links.unlinked_lines?.length" class="warning" role="status">
            <p>{{ tx('Строки выписки нового банка, которые нужно сопоставить вручную: {count}', {count: links.totals?.unlinked_lines ?? links.unlinked_lines.length}) }}</p>
            <ul><li v-for="item in links.unlinked_lines" :key="item.line_id">{{ tx('Строка {line} выписки № {batch}', {line: item.line, batch: item.batch_id}) }} · {{ dateRu(item.date) }} · {{ money(item.amount) }} · {{ item.counterparty }}</li></ul>
          </div>
          <div v-if="links.released_lines?.length" class="notice" role="status">
            <p>{{ tx('Строки, которые больше не повторяют ручные операции (их операции связаны с другими строками): {count}. Их проведёт «Повторная проверка выписки».', {count: links.totals?.released_lines ?? links.released_lines.length}) }}</p>
            <ul><li v-for="item in links.released_lines" :key="item.line_id">{{ tx('Строка {line} выписки № {batch}', {line: item.line, batch: item.batch_id}) }} · {{ dateRu(item.date) }} · {{ money(item.amount) }} · {{ item.counterparty }}</li></ul>
          </div>
        </section>
        <section v-if="review.opening_change" class="ops-move-block">
          <h4>{{ tx('Начальный остаток нового банка') }}</h4>
          <p>{{ tx('Начальный остаток «{account}»: {before} → {after}.', {account: review.opening_change.account,
            before: money(review.opening_change.before), after: money(review.opening_change.after)}) }}
            {{ tx('По выписке № {id}: остаток банка на начало {date} — {amount}.', {id: review.opening_change.statement_id,
              date: dateRu(review.opening_change.statement_date), amount: money(review.opening_change.statement_opening)}) }}</p>
        </section>
        <details v-if="review.deleted_drafts?.length" class="ops-move-block" open>
          <summary>{{ tx('Удаляются черновики-копии выписки на старом банке: {count}', {count: review.deleted_drafts.length}) }}</summary>
          <ul><li v-for="item in review.deleted_drafts" :key="item.id">{{ tx('Черновик № {id} за {from} — {to}, строк: {lines}', {id: item.id,
            from: dateRu(item.period_from), to: dateRu(item.period_to), lines: item.lines}) }}</li></ul>
        </details>
        <details v-if="review.kept_in_place?.length" class="ops-move-block">
          <summary>{{ tx('Остаются на месте (взаимно погашены): {count}', {count: review.kept_in_place.length}) }}</summary>
          <ul><li v-for="item in review.kept_in_place" :key="item.id">{{ tx('Операция № {id} от {date}: {amount}', {id: item.id, date: dateRu(item.date), amount: money(item.amount)}) }}</li></ul>
        </details>
        <details v-if="review.warnings.length" class="ops-move-block" open>
          <summary>{{ tx('Обратите внимание: {count}', {count: review.warnings.length}) }}</summary>
          <ul><li v-for="(item, index) in review.warnings" :key="index">{{ itemText(item, tx, currency) }}</li></ul>
        </details>

        <div v-if="review.balances" class="table-card rsp-wrap"><table class="rsp"><caption>{{ tx('Остатки по учёту') }}</caption>
          <thead><tr><th>{{ tx('Счёт и день') }}</th><th class="num">{{ tx('До переноса') }}</th><th class="num">{{ tx('После переноса') }}</th></tr></thead>
          <tbody>
            <tr><td :data-l="tx('Счёт и день')">{{ review.from_account.name }} · {{ tx('с даты переноса') }}</td>
              <td class="num" :data-l="tx('До переноса')">{{ money(review.balances.source.end_before_cutoff) }}</td>
              <td class="num" :data-l="tx('После переноса')">{{ money(review.balances.source.after_from_carry_date) }}</td></tr>
            <tr><td :data-l="tx('Счёт и день')">{{ review.to_account.name }} · {{ dateRu(review.check_date) }}</td>
              <td class="num" :data-l="tx('До переноса')">{{ money(review.balances.target.check_before) }}</td>
              <td class="num" :data-l="tx('После переноса')">{{ money(review.balances.target.check_after) }}</td></tr>
            <tr><td :data-l="tx('Счёт и день')">{{ review.to_account.name }} · {{ tx('сегодня') }}</td>
              <td class="num" :data-l="tx('До переноса')">{{ money(review.balances.target.today_before) }}</td>
              <td class="num" :data-l="tx('После переноса')">{{ money(review.balances.target.today_after) }}</td></tr>
          </tbody></table></div>

        <section v-if="review.bank_check" class="ops-move-block" :class="review.bank_check.matches ? 'good' : 'bad'">
          <h4>{{ tx('Сверка с банком на конец {date}', {date: dateRu(review.bank_check.date)}) }}</h4>
          <p>{{ tx('По банку: {amount}', {amount: money(review.bank_check.bank)}) }} · {{ tx('По учёту после переноса: {amount}', {amount: money(review.bank_check.ledger)}) }}</p>
          <p>{{ tx('Не проведено в выписках: строк {count} на {amount}', {count: review.bank_check.pending.count, amount: money(review.bank_check.pending.net)}) }}</p>
          <p v-if="review.bank_check.statement !== null">{{ tx('По выписке на этот день: {amount}', {amount: money(review.bank_check.statement)}) }}</p>
          <p :class="review.bank_check.matches ? 'ops-move-good' : 'error'">{{ review.bank_check.matches ? tx('Сходится с банком.')
            : statementGap !== null ? tx('По выписке {statement}, введено {bank}: разница {difference}', {statement: money(review.bank_check.statement),
              bank: money(review.bank_check.bank), difference: `${formatCents(statementGap, currency)} ${currency}`})
            : tx('Разница: {amount}', {amount: money(review.bank_check.difference)}) }}</p>
          <p v-if="review.bank_check.matches && !review.bank_check.ledger_equals_bank" class="sub">{{ tx('Учёт совпадёт с банком, когда непроведённые строки выписок будут проведены.') }}</p>
        </section>

        <section v-if="review.funds?.after" class="ops-move-block">
          <p>{{ tx('Доступно на новом счёте на {date}: было {before}, станет {after}.', {date: dateRu(review.funds.after.as_of), before: money(review.funds.before?.available), after: money(review.funds.after.available)}) }}</p>
          <p v-if="review.funds.after.short" class="warning" role="status">{{ tx('На новом счёте не хватает денег под утверждённые заявки. Перенос это не запрещает.') }}</p>
        </section>

        <details v-if="review.statements?.length" class="ops-move-block">
          <summary>{{ tx('Выписки: {count}', {count: review.statements.length}) }}</summary>
          <ul><li v-for="item in review.statements" :key="item.id">{{ tx('Выписка № {id} за {from} — {to}', {id: item.id, from: dateRu(item.period_from), to: dateRu(item.period_to)}) }}<template v-if="item.moved"> · {{ tx('переходит на новый банк') }}</template><template v-if="item.counterpart"> · {{ tx('второй счёт перевода') }}</template>
            · {{ tx('было') }}: {{ stateLabel(item.before) }} · {{ tx('станет') }}: {{ stateLabel(item.after) }}</li></ul>
        </details>

        <template v-if="review.can_commit">
          <label class="wide">{{ tx('Причина (не короче 10 символов)') }}<textarea v-model="reason" minlength="10" maxlength="1000" required :disabled="busy"></textarea></label>
          <label class="check"><input v-model="confirmed" type="checkbox" :disabled="busy"> {{ tx('Проверил: перенести операции на новый банк') }}</label>
          <div class="form-actions"><button type="button" :disabled="!canSubmit" @click="commit">{{ busy ? tx('Переносим…') : tx('Перенести операции') }}</button></div>
        </template>
      </template>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    </section>
  </div>
</template>

<style scoped>
.ops-move{display:grid;gap:10px;margin:10px 0;min-width:0;scroll-margin-top:72px}
.ops-move-card{display:grid;gap:10px;min-width:0}
.ops-move-card h3,.ops-move-card h4,.ops-move-card p{margin:0}
.ops-move-card label{display:grid;gap:6px}
.ops-move-card label.check{display:flex;gap:8px;align-items:center}
.ops-move-card caption{text-align:left;font-weight:600;padding:8px 0}
.ops-move-block{display:grid;gap:6px;min-width:0}
.ops-move-block ul{margin:0;padding-left:18px}
/* 2.41.1: сверка с банком — зелёная, когда сходится, и красная, когда нет (цвета статусов из ui.css). */
.ops-move-block.good,.ops-move-block.bad{padding:2px 0 2px 12px;border-left:3px solid}
.ops-move-block.good{border-left-color:var(--good)}
.ops-move-block.bad{border-left-color:var(--bad)}
.ops-move-card .ops-move-good{color:var(--good);font-weight:700}
.ops-move-card .ops-move-next{font-weight:600}
.ops-move button{max-width:100%;white-space:normal}
@media(max-width:520px){.ops-move-card .form-grid{grid-template-columns:minmax(0,1fr)}}
</style>
