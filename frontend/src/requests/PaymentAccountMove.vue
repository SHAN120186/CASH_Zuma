<script setup>
// 2.40.0: «Перенести заявки на другой банк» — все утверждённые неоплаченные заявки старого банка
// (карточка счёта скрыта) сразу. Сначала предпросмотр: какие заявки перейдут, какие нет и почему,
// деньги нового счёта до и после. Перенос подписан сервером: если что-то изменилось, ничего не переносится.
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {bankTargets, hiddenBanks, fundsWarning} from './paymentAccount.js';

const props = defineProps({
  api: {type: Function, required: true},
  accounts: {type: Array, default: () => []},
  rows: {type: Array, default: () => []},
  money: {type: Function, required: true},
});
const emit = defineEmits(['changed']);
const open = ref(false), busy = ref(false), error = ref(''), notice = ref(''), review = ref(null), confirmed = ref(false);
const form = ref({from_account_id: null, to_account_id: null, reason: ''});
let alive = true;

// Кнопка видна, когда в списке есть заявка, у которой сервер разрешил «Сменить банк оплаты».
const offered = computed(() => props.rows.filter(r => (r.actions || []).includes('change_bank')));
const sources = computed(() => hiddenBanks(props.accounts));
const source = computed(() => sources.value.find(a => a.id === form.value.from_account_id) || null);
const targets = computed(() => bankTargets(props.accounts, source.value));
watch(targets, list => {
  if (!list.some(a => a.id === form.value.to_account_id)) form.value.to_account_id = list[0]?.id ?? null;
});
watch(() => [form.value.from_account_id, form.value.to_account_id], () => { review.value = null; confirmed.value = false; });

function start() {
  const first = offered.value.find(r => sources.value.some(a => a.id === r.account_id));
  form.value = {from_account_id: first?.account_id ?? sources.value[0]?.id ?? null, to_account_id: null, reason: ''};
  form.value.to_account_id = targets.value[0]?.id ?? null;
  open.value = true; error.value = ''; notice.value = ''; review.value = null; confirmed.value = false;
}

const body = extra => ({method: 'POST', headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({from_account_id: form.value.from_account_id, to_account_id: form.value.to_account_id, ...extra})});

async function check() {
  if (busy.value || !source.value || !form.value.to_account_id) return;
  busy.value = true; error.value = ''; notice.value = ''; confirmed.value = false;
  try {
    const result = await props.api('/api/requests/payment-account/preview', body({}));
    if (alive) review.value = result;
  } catch (e) { if (alive) { error.value = e.message; review.value = null; } }
  finally { if (alive) busy.value = false; }
}

async function commit() {
  if (busy.value || !review.value?.eligible.length) return;
  if (!confirmed.value) { error.value = N_('Отметьте, что проверили список заявок.'); return; }
  if (form.value.reason.trim().length < 10) { error.value = N_('Укажите причину не короче 10 символов.'); return; }
  busy.value = true; error.value = '';
  try {
    const result = await props.api('/api/requests/payment-account/commit', body({token: review.value.token, reason: form.value.reason.trim()}));
    if (!alive) return;
    const lines = (result.review_statements || []).reduce((sum, item) => sum + item.lines, 0);
    notice.value = [tx('Перенесено заявок: {count}.', {count: result.moved}),
      fundsWarning(result.funds, review.value.currency, props.money),
      lines ? tx('В выписках нового банка ждут проверки строки: {count}. Проверьте их в «Банк и касса».', {count: lines}) : ''].filter(Boolean).join(' ');
    review.value = null; open.value = false;
    emit('changed', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    // Состав или версии заявок изменились: предпросмотр нужно повторить.
    if (e.status === 409) review.value = null;
  } finally { if (alive) busy.value = false; }
}
onUnmounted(() => { alive = false; });
</script>

<template>
  <div v-if="offered.length || notice" class="pay-move">
    <button v-if="offered.length && !open" type="button" class="secondary" @click="start">{{ tx('Перенести заявки на другой банк') }}</button>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <section v-if="open" class="card pay-move-card" :aria-label="tx('Перенести заявки на другой банк')">
      <h3>{{ tx('Перенести заявки на другой банк') }}</h3>
      <p class="sub">{{ tx('Утверждённые неоплаченные заявки старого банка перейдут на новый счёт той же валюты. Сумма, получатель, статья, дата и согласования не меняются.') }}</p>
      <div class="form-grid">
        <label>{{ tx('Старый банк') }}<select v-model="form.from_account_id" :disabled="busy">
          <option v-for="a in sources" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select></label>
        <label>{{ tx('Новый банк') }}<select v-model="form.to_account_id" :disabled="busy || !targets.length">
          <option v-for="a in targets" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select></label>
      </div>
      <p v-if="source && !targets.length" class="warning" role="status">{{ tx('Нет действующего банковского счёта в {currency} этой компании.', {currency: source.currency}) }}</p>
      <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="open = false">{{ tx('Отмена') }}</button>
        <button type="button" :disabled="busy || !source || !form.to_account_id" @click="check">{{ busy && !review ? tx('Проверяем…') : tx('Проверить заявки') }}</button></div>
      <template v-if="review">
        <p v-if="!review.eligible.length" class="warning" role="status">{{ tx('Нет заявок, которые можно перенести на этот банк.') }}</p>
        <div v-if="review.eligible.length" class="table-card rsp-wrap"><table class="rsp"><caption>{{ tx('Перейдут на новый банк: {count}', {count: review.eligible.length}) }}</caption>
          <thead><tr><th>{{ tx('Заявка') }}</th><th>{{ tx('Получатель') }}</th><th class="num">{{ tx('Сумма') }}</th><th>{{ tx('Оплатить до') }}</th></tr></thead>
          <tbody><tr v-for="r in review.eligible" :key="r.id"><td :data-l="tx('Заявка')">{{ r.number }}</td>
            <td :data-l="tx('Получатель')">{{ r.counterparty }}<small v-if="r.counterparty_inn">{{ tx('ИНН {inn}', {inn: r.counterparty_inn}) }}</small><small v-if="r.link_ledger_ids?.length" class="link-hint">{{ tx('Списание уже учтено выпиской нового банка (операция № {ids}): после переноса привяжите его к заявке в «Операции» → выписка → «Заявки, уже оплаченные банком».', {ids: r.link_ledger_ids.join(', ')}) }}</small></td>
            <td class="num" :data-l="tx('Сумма')"><b>{{ money(r.amount) }}</b> {{ review.currency }}</td><td :data-l="tx('Оплатить до')">{{ r.date }}</td></tr></tbody></table></div>
        <div v-if="review.blocked.length" class="table-card rsp-wrap"><table class="rsp"><caption>{{ tx('Останутся на старом банке: {count}', {count: review.blocked.length}) }}</caption>
          <thead><tr><th>{{ tx('Заявка') }}</th><th class="num">{{ tx('Сумма') }}</th><th>{{ tx('Почему') }}</th></tr></thead>
          <tbody><tr v-for="r in review.blocked" :key="r.id"><td :data-l="tx('Заявка')">{{ r.number }} · {{ r.counterparty }}</td>
            <td class="num" :data-l="tx('Сумма')">{{ money(r.amount) }} {{ review.currency }}</td>
            <td :data-l="tx('Почему')">{{ r.reasons.map(x => tx(x)).join(' ') }}</td></tr></tbody></table></div>
        <template v-if="review.eligible.length">
          <p class="sub">{{ tx('Резерв на новом счёте: было {before}, станет {after} {currency}. Доступно после переноса: {available} {currency}.', {
            before: money(review.funds.before.reserved), after: money(review.funds.after.reserved), currency: review.currency,
            available: money(review.funds.after.available)}) }}</p>
          <p v-if="review.funds.after.short" class="warning" role="status">{{ fundsWarning(review.funds, review.currency, money) }}</p>
          <label class="wide">{{ tx('Причина (не короче 10 символов)') }}<textarea v-model="form.reason" minlength="10" maxlength="1000" required :disabled="busy"></textarea></label>
          <label class="check"><input v-model="confirmed" type="checkbox" :disabled="busy"> {{ tx('Проверил список: перенести эти заявки на новый банк') }}</label>
          <div class="form-actions"><button type="button" :disabled="busy || !confirmed" @click="commit">{{ busy ? tx('Переносим…') : tx('Перенести заявок: {count}', {count: review.eligible.length}) }}</button></div>
        </template>
      </template>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    </section>
  </div>
</template>

<style scoped>
.pay-move{display:grid;gap:10px;margin:10px 0;min-width:0}
.pay-move-card{display:grid;gap:10px;min-width:0}
.pay-move-card h3,.pay-move-card p{margin:0}
.pay-move-card label{display:grid;gap:6px}
.pay-move-card label.check{display:flex;gap:8px;align-items:center}
.pay-move-card caption{text-align:left;font-weight:600;padding:8px 0}
.pay-move button{max-width:100%;white-space:normal}
@media(max-width:520px){.pay-move-card .form-grid{grid-template-columns:minmax(0,1fr)}}
</style>
