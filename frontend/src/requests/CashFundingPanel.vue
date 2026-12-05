<script setup>
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {fundingActionAvailable, fundingStatus, tashkentToday} from './cashFunding.js';
import {bankTargets} from './paymentAccount.js';

const props = defineProps({api: {type: Function, required: true}, request: {type: Object, required: true}, money: {type: Function, required: true},
  accounts: {type: Array, default: () => []}});
const emit = defineEmits(['busy', 'changed']);
const action = ref(''), form = ref({date: '', reference: '', note: ''}), preview = ref(null), confirmed = ref(false);
const busy = ref(false), error = ref(''), notice = ref(''), uncertain = ref(false);
const funding = computed(() => props.request.cash_funding);
const batch = computed(() => funding.value?.mode === 'batch');
const canWithdraw = computed(() => fundingActionAvailable(props.request, 'withdraw'));
const canCancel = computed(() => fundingActionAvailable(props.request, 'cancel'));
const canReceive = computed(() => fundingActionAvailable(props.request, 'receive'));
const minimum = computed(() => action.value === 'receive' ? funding.value?.withdraw_date : props.request.approved_on);
const actionAllowed = computed(() => action.value === 'withdraw' ? canWithdraw.value : action.value === 'cancel' ? canCancel.value : action.value === 'receive' && canReceive.value);
const statement = computed(() => action.value === 'cancel' ? N_('Подтверждаю ошибку записи: фактического снятия и комиссии не было. Это не возврат денег из банка.') : action.value === 'withdraw'
  ? N_('Подтверждаю фактическое списание из банка, включая комиссию.')
  : N_('Подтверждаю фактическое получение наличных в кассу.'));
const unknownState = computed(() => !['draft', 'returned', 'pending', 'paid', 'cancelled', 'rejected', 'deleted'].includes(props.request.status)
  && (props.request.status !== 'approved' || !['unfunded', 'in_transit', 'received', 'cancelled'].includes(funding.value?.state)));
const needsStateCheck = computed(() => uncertain.value || unknownState.value);
const flow = computed(() => {
  if (needsStateCheck.value) return {title: N_('Проверить результат операции'),
    description: N_('Сначала обновите состояние заявки. Повторно подтверждать денежный факт пока не нужно.')};
  const status = props.request.status;
  if (funding.value.state === 'cancelled') return {done: true, title: N_('Снятие отменено'), description: N_('Ошибочные списание и комиссия отменены. Заявку можно удалить; история операций сохранится.')};
  if (funding.value.completed) return {number: 3, done: true, actor: N_('Расчётный бухгалтер / кассир'), title: N_('Касса пополнена'), description: N_('Документ пополнения завершён. Расходные заявки оплачиваются отдельно.')};
  if (status === 'paid') return {number: 4, done: true, actor: N_('Расчётный бухгалтер / кассир'), title: N_('Выдача наличных завершена'), description: N_('Оплата заявки подтверждена.')};
  if (['draft', 'returned'].includes(status)) return {number: 1, actor: N_('Автор заявки'), title: N_('Подготовка и согласование'),
    description: N_('Автор отправляет заявку; бухгалтер проверяет реквизиты, затем проходят нужные согласования.'),
    next: N_('После утверждения расчётный бухгалтер фиксирует списание банка.')};
  if (status === 'pending') {
    const stages = {
      check: {actor: N_('Расчётный бухгалтер'), description: N_('Проверьте реквизиты и вложения. Решение укажите внизу карточки заявки.')},
      finance: {actor: N_('Финансовый директор'), description: N_('Финансовый директор проверяет бюджет и дату заявки.')},
      director: {actor: N_('Директор'), description: N_('Директор подтверждает заявку по сохранённому маршруту согласования.')},
    };
    return {number: 1, title: N_('Согласование заявки'), actor: N_('Согласующие заявки'),
      description: N_('Заявка проходит согласование. Денежные этапы начнутся после утверждения.'),
      ...stages[props.request.approval_stage], next: N_('После утверждения расчётный бухгалтер фиксирует списание банка.')};
  }
  if (status !== 'approved') return null;
  if (funding.value.state === 'unfunded') return {number: 2, actor: N_('Расчётный бухгалтер'), title: N_('Списание денег из банка'),
    description: N_('Расчётный бухгалтер фиксирует уже выполненное списание банка вместе с комиссией.'),
    next: N_('Далее расчётный бухгалтер или кассир подтверждает получение наличных в кассу.')};
  if (funding.value.state === 'in_transit') return {number: 3, actor: N_('Расчётный бухгалтер / кассир'), title: N_('Получение наличных в кассу'),
    description: canReceive.value ? N_('Списание банка учтено. Подтвердите фактическое получение наличных в кассу.')
      : N_('Списание банка учтено. Передайте этот этап расчётному бухгалтеру или кассиру: он подтверждает фактическое получение наличных.'),
    next: N_('После приёма расчётный бухгалтер или кассир отдельно подтверждает выдачу денег получателю.')};
  return {number: 4, actor: N_('Расчётный бухгалтер / кассир'), title: batch.value ? N_('Выдача по заявкам') : N_('Выдача денег получателю'),
    description: batch.value ? N_('Расчётный бухгалтер или кассир проводит и отслеживает выдачу в блоке «Оплата нескольких заявок» ниже.')
      : N_('Расчётный бухгалтер или кассир фиксирует фактическую выдачу получателю кнопкой «Факт оплаты» внизу карточки.')};
});
let alive = true, generation = 0;
const json = body => ({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
function invalidPreview() { preview.value = null; confirmed.value = false; }
watch(() => [form.value.date, form.value.reference, form.value.note], () => { generation++; invalidPreview(); });
watch(() => [props.request, props.request.id, props.request.company_id, props.request.account_id, props.request.currency,
  props.request.status, props.request.version, props.request.actions?.join('|'), funding.value?.version, funding.value?.state,
  funding.value?.can_withdraw, funding.value?.can_receive, funding.value?.can_cancel], () => {
  generation++; invalidPreview();
  if (!actionAllowed.value) action.value = '';
  if (!canChangeBank.value) bankForm.value = null;
});
// Another request, or the plan changed under the form (another bank, a new revision): a half-filled bank change never
// carries over to data it was not built for.
watch(() => [props.request.id, funding.value?.version, funding.value?.bank_account_id], () => { bankForm.value = null; });
function start(which) {
  if (busy.value || uncertain.value || !fundingActionAvailable(props.request, which)) return;
  action.value = which; form.value = {date: which === 'cancel' ? funding.value.withdraw_date : tashkentToday(), reference: which === 'cancel' ? funding.value.withdraw_reference : '', note: ''};
  error.value = ''; notice.value = ''; invalidPreview();
}
function working(value) { busy.value = value; emit('busy', value); }
function body() { return {version: funding.value.version, date: form.value.date, reference: form.value.reference.trim(), note: form.value.note.trim()}; }
async function refresh() {
  if (busy.value) return;
  working(true); error.value = '';
  try {
    const row = await props.api(`/api/requests/${props.request.id}`);
    if (!alive) return;
    uncertain.value = false; action.value = ''; invalidPreview(); emit('changed', row);
    notice.value = N_('Состояние заявки проверено. Повторная операция не создавалась.');
  } catch (failure) { if (alive) error.value = failure.message; }
  finally { if (alive) working(false); }
}
async function check() {
  if (busy.value || uncertain.value || !actionAllowed.value) return;
  const current = ++generation, id = props.request.id, which = action.value, data = body();
  invalidPreview(); working(true); error.value = ''; notice.value = '';
  try {
    const result = await props.api(`/api/requests/${id}/cash-funding/${which}/preview`, json(data));
    if (!alive || current !== generation || props.request.id !== id || action.value !== which) return;
    if (!result?.token || result.request_id !== id || result.action !== which || result.version !== data.version
      || result.date !== data.date || result.reference !== data.reference || result.currency !== props.request.currency
      || result.gross_amount !== funding.value.gross_amount || result.net_amount !== funding.value.net_amount
      || result.fee_amount !== funding.value.fee_amount) throw new Error(tx('Сервер не вернул подтверждение проверки.'));
    preview.value = result;
  } catch (failure) {
    if (!alive || current !== generation) return;
    error.value = failure.message;
    // The plan changed meanwhile (for example its bank): the card is checked again instead of resending a stale version.
    if ([409, 428].includes(failure.status)) { uncertain.value = true; action.value = ''; }
  } finally { if (alive) working(false); }
}
async function commit() {
  if (busy.value || uncertain.value || !actionAllowed.value || !preview.value?.token || !confirmed.value) return;
  const current = ++generation, id = props.request.id, which = action.value;
  const data = {...body(), token: preview.value.token, confirm: true};
  invalidPreview(); working(true); error.value = ''; notice.value = '';
  try {
    const row = await props.api(`/api/requests/${id}/cash-funding/${which}/commit`, json(data));
    if (!alive || current !== generation || props.request.id !== id) return;
    if (row?.id !== id || row.status !== 'approved' || row.cash_funding?.id !== funding.value.id
      || !(Number.isInteger(row.cash_funding?.version) && row.cash_funding.version > data.version)
      || row.cash_funding.state !== (which === 'cancel' ? 'cancelled' : which === 'withdraw' ? 'in_transit' : 'received')
      || row.cash_funding.gross_amount !== funding.value.gross_amount || row.cash_funding.net_amount !== funding.value.net_amount
      || row.cash_funding.fee_amount !== funding.value.fee_amount) throw new Error(tx('Ответ о проведении не получен. Проверьте состояние заявки перед дальнейшими действиями.'));
    action.value = ''; emit('changed', row, {saved: true});
    notice.value = which === 'cancel' ? N_('Ошибочные списание и комиссия отменены. Заявку можно удалить; история операций сохранится.') : which === 'withdraw' ? batch.value ? N_('Списание банка и комиссия учтены. Выдача по выбранным заявкам ещё не проведена.') : N_('Списание банка и комиссия учтены. Заявка ещё не оплачена.') : batch.value ? N_('Наличные получены в кассу. Выберите заявки для групповой выдачи.') : N_('Наличные получены в кассу. Заявка готова к оплате по прежним правилам.');
  } catch (failure) {
    if (!alive || current !== generation) return;
    if (failure.status == null || failure.status >= 502) {
      uncertain.value = true; action.value = '';
      error.value = N_('Ответ о проведении не получен. Проверьте состояние заявки перед дальнейшими действиями.');
    } else {
      error.value = failure.message;
      if ([409, 428].includes(failure.status)) { uncertain.value = true; action.value = ''; }
    }
  } finally { if (alive) working(false); }
}
// 2.48.0: «Сменить банк» — the bank the cash will leave from, while no money has moved; the approval stays.
// The banks come with the card (bootstrap accounts, as in «Сменить банк оплаты»): an active card of the same company
// and currency, not hidden (an old bank is never offered), other than the current one. The server checks it all again.
const bankForm = ref(null), banks = ref([]);
const canChangeBank = computed(() => (props.request.actions || []).includes('cash_bank') && funding.value?.state === 'unfunded');
function openBankChange() {
  if (busy.value || !canChangeBank.value) return;
  error.value = ''; notice.value = '';
  banks.value = bankTargets(props.accounts, {id: funding.value.bank_account_id, company_id: props.request.company_id,
    currency: props.request.currency});
  bankForm.value = {bank_account_id: banks.value.length === 1 ? banks.value[0].id : '', reason: ''};
}
async function saveBankChange() {
  if (busy.value || uncertain.value || !bankForm.value?.bank_account_id || bankForm.value.reason.trim().length < 10) return;
  const id = props.request.id;
  working(true); error.value = ''; notice.value = '';
  let saved = false;
  try {
    await props.api(`/api/requests/${id}/cash-funding/bank`, json({version: funding.value.version,
      bank_account_id: Number(bankForm.value.bank_account_id), reason: bankForm.value.reason.trim()}));
    saved = true;
    if (!alive) return;
    bankForm.value = null;
    notice.value = N_('Банк изменён. Согласование заявки сохранено.');
    const row = await props.api(`/api/requests/${id}`);
    if (!alive || props.request.id !== id) return;
    emit('changed', row);
  } catch (failure) {
    if (!alive) return;
    if (saved || failure.status == null || failure.status >= 502 || [409, 428].includes(failure.status)) {
      // Saved but not re-read, no answer, or the plan changed first: the card is checked again, never resent blindly.
      bankForm.value = null; uncertain.value = true;
      error.value = saved ? N_('Банк изменён, но карточка не обновилась. Проверьте состояние заявки.')
        : failure.status == null || failure.status >= 502 ? N_('Ответ о смене банка не получен. Проверьте состояние заявки перед повтором.')
          : failure.message;
    } else error.value = failure.message;
  } finally { if (alive) working(false); }
}
onUnmounted(() => { alive = false; generation++; emit('busy', false); });
</script>

<template>
  <section v-if="funding" class="cash-funding-panel" :aria-label="tx('Наличные через банк')">
    <div class="section-head"><h3>{{ funding.source==='counterparty'?tx('Наличные через контрагента'):tx('Наличные через банк') }}</h3><span class="pill" :class="!needsStateCheck && funding.state === 'received' ? 'good' : 'warn'">{{ needsStateCheck ? tx('Состояние уточняется') : fundingStatus(request) }}</span></div>
    <p v-if="batch" class="sub"><b>{{ tx('Пополнение кассы для нескольких заявок') }}</b></p>
    <div v-if="flow" class="cash-funding-step" :class="{complete: flow.done}" aria-live="polite">
      <span class="cash-funding-step-number" aria-hidden="true">{{ flow.done ? '✓' : flow.number || '?' }}</span>
      <div>
        <small class="cash-funding-step-owner">{{ flow.number ? tx('Шаг {step} из 4 · {actor}', {step: flow.number, actor: tx(flow.actor)}) : tx('Проверка состояния') }}</small>
        <h4>{{ tx(flow.title) }}</h4>
        <p>{{ tx(flow.description) }}</p>
        <p v-if="flow.next" class="sub cash-funding-next">{{ tx(flow.next) }}</p>
      </div>
    </div>
    <p v-if="notice" class="notice" role="status">{{ tx(notice) }}</p>
    <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    <div v-if="needsStateCheck" class="actions"><button type="button" class="secondary" :disabled="busy" @click="refresh">{{ tx('Проверить состояние заявки') }}</button></div>
    <div v-else-if="!action" class="actions">
      <button v-if="canWithdraw" type="button" :disabled="busy" @click="start('withdraw')">{{ tx('Зафиксировать списание банка') }}</button>
      <button v-if="canCancel" type="button" class="secondary" :disabled="busy" @click="start('cancel')">{{ tx('Отменить снятие') }}</button>
      <button v-if="canReceive" type="button" :disabled="busy" @click="start('receive')">{{ tx('Принять наличные в кассу') }}</button>
    </div>
    <form v-if="action && actionAllowed" class="cash-funding-action" :aria-label="action === 'cancel' ? tx('Отменить снятие') : action === 'withdraw' ? tx('Списание денег из банка') : tx('Получение наличных в кассу')" @submit.prevent="check">
      <p v-if="action === 'cancel'" class="notice">{{ tx('Только для ошибки ввода. Отменяются списание банка и комиссия на исходную дату. Касса не пополняется.') }}</p>
      <div class="form-grid">
        <label v-if="action !== 'cancel'">{{ action === 'withdraw' ? tx('Дата списания банка') : tx('Дата получения в кассу') }}<input v-model="form.date" type="date" :min="minimum || undefined" :max="tashkentToday()" :disabled="busy" required></label>
        <label v-if="action !== 'cancel'">{{ action === 'withdraw' ? tx('Номер банковского документа') : tx('Номер приходного кассового документа') }}<input v-model="form.reference" maxlength="120" :disabled="busy" required></label>
        <label class="wide">{{ action === 'cancel' ? tx('Причина отмены (не менее 10 символов)') : tx('Комментарий (необязательно)') }}<textarea v-model="form.note" :required="action === 'cancel'" :minlength="action === 'cancel' ? 10 : undefined" maxlength="1000" :disabled="busy"></textarea></label>
      </div>
      <p v-if="action === 'withdraw'" class="sub">{{ batch ? tx('Учитывается выполненное списание. После получения наличных выдача по выбранным заявкам подтверждается отдельно.') : tx('Учитывается выполненное списание. Команда в банк не отправляется; выдача по заявке остаётся отдельным действием.') }}</p>
      <template v-if="preview">
        <p class="notice">{{ action === 'cancel' ? tx('Будет отменено: списание {gross} {currency}, включая комиссию {fee}.', {gross: money(funding.gross_amount), fee: money(funding.fee_amount), currency: request.currency}) : action === 'withdraw' ? tx('Проверено списание банка: {gross} {currency}, комиссия {fee}, наличные {net}.', {gross: money(funding.gross_amount), fee: money(funding.fee_amount), net: money(funding.net_amount), currency: request.currency}) : tx('Проверено получение в кассу: {net} {currency}.', {net: money(funding.net_amount), currency: request.currency}) }}</p>
        <label class="cash-funding-attest"><input v-model="confirmed" type="checkbox" :disabled="busy">{{ tx(statement) }}</label>
      </template>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="busy" @click="action = ''; invalidPreview()">{{ tx('Отмена') }}</button>
        <button v-if="!preview" type="submit" :disabled="busy">{{ busy ? tx('Проверяем…') : tx('Проверить данные') }}</button>
        <button v-else type="button" :disabled="busy || !confirmed" @click="commit">{{ busy ? tx('Сохраняем…') : action === 'cancel' ? tx('Подтвердить отмену снятия') : action === 'withdraw' ? tx('Подтвердить списание банка') : tx('Подтвердить получение в кассу') }}</button>
      </div>
    </form>
    <form v-if="bankForm" class="cash-funding-action" :aria-label="tx('Сменить банк')" @submit.prevent="saveBankChange">
      <p class="sub">{{ tx('Меняется только банк, с которого уйдут деньги. Сумма, касса и комиссия остаются, согласование заявки сохраняется.') }}</p>
      <p v-if="!banks.length" class="notice">{{ tx('Другого действующего банка в этой валюте нет.') }}</p>
      <div v-else class="form-grid">
        <label>{{ tx('Новый банк') }}<select v-model="bankForm.bank_account_id" :disabled="busy" required>
          <option value="" disabled>{{ tx('Выберите банк') }}</option>
          <option v-for="bank in banks" :key="bank.id" :value="bank.id">{{ bank.name }}</option></select></label>
        <label class="wide">{{ tx('Причина (не менее 10 символов)') }}<textarea v-model="bankForm.reason" minlength="10" maxlength="1000" :disabled="busy" required></textarea></label>
      </div>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="busy" @click="bankForm = null">{{ tx('Отмена') }}</button>
        <button v-if="banks.length" type="submit" :disabled="busy || !bankForm.bank_account_id || bankForm.reason.trim().length < 10">{{ busy ? tx('Сохраняем…') : tx('Сменить банк') }}</button>
      </div>
    </form>
    <p v-if="funding.source==='counterparty'">{{tx('Фирма, передающая наличные')}}: {{funding.intermediary_name}} · {{funding.intermediary_inn}}<br>{{tx('Удержание относится к посреднику. Банковская комиссия проводится отдельно.')}}</p>
      <dl class="kv cash-funding-details">
      <dt>{{ tx('Банковский счёт') }}</dt><dd>{{ funding.bank_account }}
        <button v-if="canChangeBank && !bankForm && !action" type="button" class="ghost cash-funding-bank-btn" :disabled="busy" @click="openBankChange">{{ tx('Сменить банк') }}</button></dd>
      <dt>{{ tx('Касса') }}</dt><dd>{{ request.account }}</dd>
      <dt>{{ tx('Всего списать с банка') }}</dt><dd class="num">{{ money(funding.gross_amount) }} {{ request.currency }}</dd>
      <dt>{{ tx('Комиссия') }} · {{ funding.fee_percent }}%</dt><dd class="num">{{ money(funding.fee_amount) }} {{ request.currency }}<small v-if="funding.fee_category_name"> · {{ funding.fee_category_name }}</small></dd>
      <dt>{{ batch ? tx('Сумма пополнения кассы') : tx('Сумма наличной заявки') }}</dt><dd class="num"><b>{{ money(funding.net_amount) }} {{ request.currency }}</b></dd>
      <template v-if="funding.withdraw_date"><dt>{{ tx('Списание банка') }}</dt><dd>{{ funding.withdraw_date }} · {{ funding.withdraw_reference }}</dd></template>
      <template v-if="funding.receive_date"><dt>{{ tx('Получение в кассу') }}</dt><dd>{{ funding.receive_date }} · {{ funding.receive_reference }}</dd></template>
    </dl>
  </section>
</template>

<style scoped>
.cash-funding-panel{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--surface-muted);margin:16px 0;min-width:0}
.cash-funding-panel .section-head{flex-wrap:wrap;gap:8px}.cash-funding-panel h3{margin:0}.cash-funding-panel .kv{margin:16px 0 0;overflow-wrap:anywhere}.cash-funding-panel .kv dd{min-width:0;white-space:normal}
.cash-funding-step{display:grid;grid-template-columns:32px minmax(0,1fr);gap:12px;margin:14px 0;padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--surface);overflow-wrap:anywhere}
.cash-funding-step-number{display:flex;align-items:center;justify-content:center;width:32px;height:32px;border-radius:50%;background:var(--primary-soft);color:var(--primary);font-weight:800}.cash-funding-step.complete .cash-funding-step-number{background:var(--good-soft);color:var(--good)}
.cash-funding-bank-btn{margin-left:8px;padding:2px 10px;font-size:13px}
.cash-funding-step-owner{display:block;color:var(--muted);font-size:12px;font-weight:700;line-height:1.5}.cash-funding-step h4{margin:4px 0 6px;font-size:15px;line-height:1.45}.cash-funding-step p{margin:0;font-size:13px;line-height:1.6}.cash-funding-step .cash-funding-next{margin-top:7px}
.cash-funding-action{margin-top:14px;padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--surface);min-width:0}.cash-funding-action h4{margin:0 0 14px;font-size:14px}.cash-funding-action .sub{font-size:12px;line-height:1.6}.cash-funding-panel button{max-width:100%;white-space:normal;overflow-wrap:anywhere;text-align:center}.cash-funding-attest{display:flex;align-items:flex-start;gap:12px;margin:16px 0;font-size:16px;font-weight:700;line-height:1.6}.cash-funding-attest input{width:24px;height:24px;flex:none;margin-top:2px;accent-color:var(--primary)}
@media(max-width:520px){.cash-funding-panel{padding:12px}.cash-funding-step{padding:12px;gap:10px}.cash-funding-action{padding:12px}.cash-funding-panel .kv,.cash-funding-action .form-grid{grid-template-columns:minmax(0,1fr)}.cash-funding-panel .kv{gap:5px}.cash-funding-panel .kv dd{margin-bottom:7px;margin-left:0}.cash-funding-panel .actions,.cash-funding-panel .form-actions{flex-wrap:wrap}.cash-funding-panel .actions button,.cash-funding-panel .form-actions button{width:100%}}
</style>
