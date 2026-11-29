<script setup>
// Оплата заявки корпоративной картой: сколько оплачено картой и комиссия. Остатки карты здесь не показываются:
// они видны в разделе «Банк и касса». Оплату отмечает расчётный бухгалтер; ошибочную оплату отменяет руководство.
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {units, decimal, plainAmount, dateRu} from './treasury.js';
import {tashkentToday} from './cashFunding.js';
import MoneyInput from '../MoneyInput.vue';

const props = defineProps({api: {type: Function, required: true}, request: {type: Object, required: true}, card: {type: Object, required: true},
  money: {type: Function, required: true}});
const emit = defineEmits(['busy', 'changed']);
const action = ref(''), busy = ref(false), error = ref(''), notice = ref('');
const pay = ref({date: tashkentToday(), reference: '', fee_amount: '', fee_category_id: null, note: ''});
const cancelReason = ref('');
let alive = true;
// Форма заполняется из плана, только когда карточка сменилась, а не после каждой перезагрузки данных
// (отдельные источники: перечитанная та же карточка не стирает введённые дату, чек и комиссию).
watch([() => props.card.id, () => props.card.version, () => props.card.state], () => {
  pay.value = {date: tashkentToday(), reference: '', note: '',
    fee_amount: units(props.card.fee_amount) > 0n ? String(props.card.fee_amount).replace(/\.00$/, '') : '',
    fee_category_id: props.card.fee_category_id ?? props.card.fee_categories?.[0]?.id ?? null};
}, {immediate: true});
// Действие, которое сервер больше не разрешает (оплату уже провели, отмену уже сделали), закрывается: иначе кнопки пропадут.
watch(() => !action.value || props.card['can_' + action.value], allowed => { if (!allowed) action.value = ''; });

const cur = computed(() => props.card.currency);
const paid = computed(() => props.card.state === 'paid');
const hasFee = computed(() => (units(pay.value.fee_amount) ?? 0n) > 0n);
const total = computed(() => {
  const amount = units(props.card.amount), fee = String(pay.value.fee_amount ?? '').trim() ? units(pay.value.fee_amount) : 0n;
  return amount == null || fee == null ? null : decimal(amount + fee);
});
const json = body => ({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
function working(value) { busy.value = value; emit('busy', value); }

async function run(path, body, message) {
  if (busy.value) return;
  working(true); error.value = ''; notice.value = '';
  try {
    const result = await props.api(path, json(body));
    if (!alive) return;
    action.value = ''; notice.value = message; emit('changed', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    if ([409, 428].includes(e.status)) emit('changed');
  }
  finally { if (alive) working(false); }
}
function submitPayment() {
  run(`/api/treasury/requests/${props.request.id}/card-pay`, {version: props.card.version, request_version: props.request.version,
    date: pay.value.date, reference: pay.value.reference, fee_amount: hasFee.value ? plainAmount(pay.value.fee_amount) : '',
    fee_category_id: hasFee.value ? pay.value.fee_category_id : null, note: pay.value.note},
    N_('Оплата картой проведена.'));
}
function cancelPayment() {
  run(`/api/treasury/requests/${props.request.id}/card-cancel`, {version: props.card.version, reason: cancelReason.value},
    N_('Ошибочная оплата картой отменена: операции сторнированы исходной датой.'));
}
onUnmounted(() => { alive = false; emit('busy', false); });
</script>

<template>
  <section class="treasury-panel" :aria-label="tx('Оплата корпоративной картой')">
    <div class="panel-head"><h3>{{ tx('Оплата корпоративной картой') }}</h3>
      <span class="pill" :class="paid ? 'good' : 'gray'">{{ paid ? tx('Оплачено картой') : tx('Ожидает оплаты') }}</span></div>
    <dl class="kv treasury-kv">
      <dt>{{ tx('Карта') }}</dt><dd>{{ card.account }}</dd>
      <dt>{{ tx('Сумма') }}</dt><dd class="num">{{ money(card.amount) }} {{ cur }}</dd>
      <template v-if="paid">
        <dt>{{ tx('Комиссия') }}</dt><dd class="num">{{ money(card.actual_fee || '0') }} {{ cur }}<small v-if="card.fee_category" class="sub"> · {{ card.fee_category }}</small></dd>
        <dt>{{ tx('Оплачено корпоративной картой') }}</dt><dd class="num"><b>{{ money(card.total) }} {{ cur }}</b> · {{ dateRu(card.paid_date) }}<template v-if="card.paid_reference"> · {{ tx('чек {ref}', {ref: card.paid_reference}) }}</template></dd>
      </template>
      <template v-else>
        <dt>{{ tx('Комиссия по заявке') }}</dt><dd class="num">{{ money(card.fee_amount) }} {{ cur }} <small class="sub">({{ card.fee_percent }}%)</small></dd>
      </template>
    </dl>
    <p v-if="paid" class="sub">{{ tx('Чек можно приложить ниже, в «Прочие подтверждающие документы».') }}</p>
    <p v-if="notice" class="notice" role="status">{{ tx(notice) }}</p>
    <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    <div v-if="!action" class="actions">
      <button v-if="card.can_pay" type="button" :disabled="busy" @click="action = 'pay'">{{ tx('Оплачено картой') }}</button>
      <button v-if="card.can_cancel" type="button" class="ghost" :disabled="busy" @click="action = 'cancel'">{{ tx('Отменить ошибочную оплату') }}</button>
    </div>
    <form v-if="action === 'pay' && card.can_pay" class="treasury-action" @submit.prevent="submitPayment">
      <h4>{{ tx('Оплата корпоративной картой') }}</h4>
      <div class="form-grid">
        <label>{{ tx('Дата оплаты') }}<input v-model="pay.date" type="date" :max="tashkentToday()" required :disabled="busy"></label>
        <label>{{ tx('Номер чека (необязательно)') }}<input v-model="pay.reference" maxlength="120" :disabled="busy"></label>
        <label>{{ tx('Комиссия, {currency} (необязательно)', {currency: cur}) }}<MoneyInput v-model="pay.fee_amount" :disabled="busy" /></label>
        <label v-if="hasFee">{{ tx('Статья комиссии') }}<select v-model="pay.fee_category_id" required :disabled="busy">
          <option v-for="c in card.fee_categories" :key="c.id" :value="c.id">{{ c.name }}</option></select></label>
        <label class="wide">{{ tx('Комментарий (необязательно)') }}<textarea v-model="pay.note" maxlength="1000" rows="2" :disabled="busy"></textarea></label>
      </div>
      <p v-if="total" class="notice">{{ tx('Оплачено картой: {total} {currency}.', {total: money(total), currency: cur}) }}</p>
      <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="action = ''">{{ tx('Отмена') }}</button>
        <button type="submit" :disabled="busy">{{ busy ? tx('Сохраняем…') : tx('Сохранить оплату') }}</button></div>
    </form>
    <form v-if="action === 'cancel' && card.can_cancel" class="treasury-action" @submit.prevent="cancelPayment">
      <p class="notice">{{ tx('Только для ошибки ввода: оплата и комиссия сторнируются исходной датой, заявка снова ждёт оплаты.') }}</p>
      <label class="wide">{{ tx('Причина отмены (не менее 10 символов)') }}<textarea v-model="cancelReason" minlength="10" maxlength="1000" required :disabled="busy"></textarea></label>
      <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="action = ''">{{ tx('Назад') }}</button>
        <button type="submit" :disabled="busy">{{ tx('Отменить оплату картой') }}</button></div>
    </form>
  </section>
</template>

<style scoped>
.treasury-panel{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--surface-muted);margin:16px 0;min-width:0}
.panel-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}.panel-head h3{margin:0}
.treasury-kv{overflow-wrap:anywhere;margin-top:12px}.treasury-kv dd{min-width:0;white-space:normal}
.treasury-action{margin-top:14px;padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--surface);min-width:0}.treasury-action h4{margin:0 0 12px}
.treasury-panel button{max-width:100%;white-space:normal}
.treasury-action > label{display:grid;gap:6px}
@media(max-width:520px){.treasury-panel{padding:12px}.treasury-kv,.treasury-action .form-grid{grid-template-columns:minmax(0,1fr)}.treasury-panel .actions,.treasury-panel .form-actions{flex-wrap:wrap}}
</style>
