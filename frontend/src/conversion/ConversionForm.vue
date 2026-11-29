<script setup>
// «Конвертация» в карточке валютной заявки: сумы со своего банковского счёта → валюта на счёт заявки по курсу, одним шагом.
// Обязательны счёт, сумма, курс (или сколько валюты пришло) и дата; комиссия, номер документа и комментарий — по желанию.
// Расчёт здесь только подсказка: сервер повторяет его и решает окончательно
// (app/treasury.py, POST /api/treasury/requests/{id}/conversions).
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {ambiguousRate, conversionPreview, plainAmount, positive, units, shown} from '../requests/treasury.js';
import {tashkentToday} from '../requests/cashFunding.js';
import MoneyInput from '../MoneyInput.vue';

const props = defineProps({
  api: {type: Function, required: true},
  accounts: {type: Array, default: () => []},
  categories: {type: Array, default: () => []},
  // Валютная заявка, под которую покупают валюту: {id, version, number, account, currency, amount, bought, plan}. Валюта приходит на её счёт.
  // plan (2.39.0) — заявку перевели в валюту на проверке: сумы, курс и сумовой счёт подставляются в первую покупку.
  request: {type: Object, required: true},
});
const emit = defineEmits(['close', 'done', 'busy', 'stale']);
const busy = ref(false), error = ref('');
let alive = true;

// Скрытые карточкой счета («Скрыть карточку») не предлагаются, как и в других денежных формах; без видимых — все.
const sources = computed(() => {
  const all = props.accounts.filter(a => a.kind === 'bank' && a.currency === 'UZS' && !a.archived);
  const visible = all.filter(a => !a.hidden_from_list);
  return visible.length ? visible : all;
});
const feeCategories = computed(() => props.categories
  .filter(c => c.type === 'outcome' && !c.retired && !['unclassified', 'conversion'].includes(c.activity))
  .sort((a, b) => Number(!/комисс/i.test(a.name)) - Number(!/комисс/i.test(b.name)) || a.name.localeCompare(b.name)));

const form = ref({date: tashkentToday(), from_account_id: null, uzs_amount: '', rate: '', currency_amount: '',
  fee_amount: '', fee_category_id: null, reference: '', note: ''});
// 2.39.0: первая покупка под заявку, переведённую в валюту на проверке, — сумы, курс и счёт из проверки (сверить с банком).
const plan = computed(() => (props.request.plan && !positive(props.request.bought) ? props.request.plan : null));
if (plan.value) Object.assign(form.value, {uzs_amount: plan.value.uzs_amount, rate: String(plan.value.rate ?? '').replace(/\.0+$/, '')});
watch(sources, list => {
  if (form.value.from_account_id || !list.length) return;
  form.value.from_account_id = list.some(a => a.id === plan.value?.from_account_id) ? plan.value.from_account_id : list[0].id;
}, {immediate: true});
watch(feeCategories, list => { if (!form.value.fee_category_id && list.length) form.value.fee_category_id = list[0].id; }, {immediate: true});

const source = computed(() => props.accounts.find(a => a.id === form.value.from_account_id) || null);
const currency = computed(() => props.request.currency);

// Валюта считается по курсу, пока пользователь не впишет сумму сам (банк мог зачислить чуть иначе).
const manualCurrency = ref(false);
const preview = computed(() => conversionPreview(form.value.uzs_amount, form.value.rate));
watch(() => preview.value.currency, value => { if (!manualCurrency.value) form.value.currency_amount = value || ''; }, {immediate: true});
function typedCurrency(value) { form.value.currency_amount = value; manualCurrency.value = String(value ?? '').trim() !== ''; }

const hasFee = computed(() => (units(form.value.fee_amount) ?? 0n) > 0n);
const credited = computed(() => units(form.value.currency_amount));
// Вписанная вручную сумма «Придёт» при указанном курсе может отличаться от расчёта не больше чем на 2% (как на сервере):
// так лишний ноль не проведёт несуществующую валюту.
const farFromRate = computed(() => {
  const byRate = units(preview.value.currency || '');
  if (!manualCurrency.value || !byRate || credited.value == null) return false;
  const diff = credited.value > byRate ? credited.value - byRate : byRate - credited.value;
  return diff * 50n > byRate;
});
// Покупка больше двух сумм заявки — почти наверняка ошибка в курсе или сумме (сервер проверяет так же).
const tooMuch = computed(() => {
  const need = units(props.request.amount ?? ''), bought = units(props.request.bought ?? '0') ?? 0n;
  const now = credited.value ?? units(preview.value.currency || '');
  return need != null && now != null && bought + now > 2n * need;
});
const ready = computed(() => Boolean(form.value.from_account_id && units(form.value.uzs_amount) > 0n
  && ((credited.value ?? 0n) > 0n || !preview.value.error) && (!hasFee.value || form.value.fee_category_id)
  && !farFromRate.value && !tooMuch.value));

async function submit() {
  if (busy.value) return;
  if (!ready.value) { error.value = preview.value.error || N_('Заполните счёт, сумму и курс.'); return; }
  busy.value = true; emit('busy', true); error.value = '';
  const body = {request_version: props.request.version, date: form.value.date, from_account_id: form.value.from_account_id,
    uzs_amount: plainAmount(form.value.uzs_amount), rate: String(form.value.rate || '').trim(),
    currency_amount: String(form.value.currency_amount || '').trim() ? plainAmount(form.value.currency_amount) : '',
    fee_amount: hasFee.value ? plainAmount(form.value.fee_amount) : '', fee_category_id: hasFee.value ? form.value.fee_category_id : null,
    reference: form.value.reference, note: form.value.note};
  try {
    const result = await props.api(`/api/treasury/requests/${props.request.id}/conversions`,
      {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (alive) emit('done', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    // Заявку изменили (например, другой бухгалтер уже провёл конвертацию): карточка перечитывает данные и версию.
    if ([409, 428].includes(e.status)) emit('stale');
  } finally { if (alive) { busy.value = false; emit('busy', false); } }
}
onUnmounted(() => { alive = false; emit('busy', false); });
</script>

<template>
  <form class="conversion-form" @submit.prevent="submit">
    <p class="sub">{{ tx('Валюта придёт на счёт заявки {number}: «{account}».', {number: request.number, account: request.account}) }}</p>
    <p v-if="plan" class="sub">{{ tx('Сумы и курс подставлены из проверки заявки. Сверьте их с банком.') }}</p>
    <div class="form-grid">
      <label>{{ tx('Со счёта (сумы)') }}<select v-model="form.from_account_id" required :disabled="busy">
        <option v-for="a in sources" :key="a.id" :value="a.id">{{ a.name }}</option></select>
        <small v-if="!sources.length" class="field-error">{{ tx('Нет сумового банковского счёта.') }}</small></label>
      <label>{{ tx('Сумма, сум') }}<MoneyInput v-model="form.uzs_amount" required :disabled="busy" :placeholder="tx('Например, 128 000 000')" /></label>
      <label>{{ tx('Курс, сумов за 1 {currency}', {currency}) }}<input v-model="form.rate" inputmode="decimal" :disabled="busy" :placeholder="tx('Например, 12 800')"></label>
      <label>{{ tx('Придёт, {currency}', {currency}) }}<MoneyInput :model-value="form.currency_amount" :disabled="busy" @update:model-value="typedCurrency" />
        <small class="sub">{{ manualCurrency ? tx('Сумма вписана вручную.') : tx('Считается по курсу; можно поправить.') }}</small></label>
      <label>{{ tx('Дата') }}<input v-model="form.date" type="date" :max="tashkentToday()" required :disabled="busy"></label>
      <label>{{ tx('Комиссия банка, сум (необязательно)') }}<MoneyInput v-model="form.fee_amount" :disabled="busy" /></label>
      <label v-if="hasFee">{{ tx('Статья комиссии') }}<select v-model="form.fee_category_id" required :disabled="busy">
        <option v-for="c in feeCategories" :key="c.id" :value="c.id">{{ c.name }}</option></select></label>
      <label>{{ tx('Номер документа банка (необязательно)') }}<input v-model="form.reference" maxlength="120" :disabled="busy"></label>
      <label class="wide">{{ tx('Комментарий (необязательно)') }}<textarea v-model="form.note" maxlength="1000" rows="2" :disabled="busy"></textarea></label>
    </div>
    <p v-if="ambiguousRate(form.rate)" class="warning" role="status">{{ tx('Курс с запятой перед тремя цифрами неоднозначен. Напишите его как 12 800 или 12800,50.') }}</p>
    <p v-if="tooMuch" class="warning" role="status">{{ tx('С этой конвертацией куплено бы больше двух сумм заявки. Проверьте курс и суммы.') }}</p>
    <p v-if="farFromRate" class="warning" role="status">{{ tx('Сумма «Придёт» отличается от расчёта по курсу ({amount} {currency}) больше чем на 2%. Проверьте курс и сумму или оставьте курс пустым, если банк зачислил другую сумму.', {amount: shown(preview.currency, currency), currency}) }}</p>
    <p v-if="ready" class="notice conversion-sum" aria-live="polite">{{ tx('Со счёта «{source}» уйдёт {uzs} сум{fee} → на счёт «{target}» придёт {amount} {currency}.', {
      source: source?.name || '', uzs: shown(form.uzs_amount, 'UZS'), target: request.account, currency,
      amount: shown(form.currency_amount || preview.currency || '0', currency),
      fee: hasFee ? ' ' + tx('и комиссия {fee} сум', {fee: shown(form.fee_amount, 'UZS')}) : ''}) }}</p>
    <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="emit('close')">{{ tx('Отмена') }}</button>
      <button type="submit" :disabled="busy || !ready">{{ busy ? tx('Проводим…') : tx('Провести конвертацию') }}</button></div>
  </form>
</template>

<style scoped>
.conversion-form{min-width:0}
.conversion-sum{font-weight:600}
@media(max-width:520px){.conversion-form .form-grid{grid-template-columns:minmax(0,1fr)}}
</style>
