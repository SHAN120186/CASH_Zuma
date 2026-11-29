<script setup>
// «Конвертация»: сумы со своего банковского счёта → валюта на валютный счёт по курсу, одним шагом.
// Обязательны счёт, сумма, курс (или сколько валюты пришло) и дата; комиссия, номер документа и комментарий — по желанию.
// Расчёт здесь только подсказка: сервер повторяет его и решает окончательно (app/treasury.py, POST /api/conversions).
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {conversionPreview, plainAmount, units, shown} from '../requests/treasury.js';
import MoneyInput from '../MoneyInput.vue';
import {tashkentToday} from '../requests/cashFunding.js';

const props = defineProps({
  api: {type: Function, required: true},
  accounts: {type: Array, default: () => []},
  categories: {type: Array, default: () => []},
  money: {type: Function, required: true},
  // Валютная заявка, под которую покупают валюту: счёт зачисления берётся из неё.
  request: {type: Object, default: null},
});
const emit = defineEmits(['close', 'done', 'busy']);
const busy = ref(false), error = ref('');
let alive = true;

const sources = computed(() => props.accounts.filter(a => a.kind === 'bank' && a.currency === 'UZS' && !a.archived));
const targets = computed(() => props.accounts.filter(a => a.kind === 'bank' && a.currency !== 'UZS' && !a.archived
  && (!props.request || a.id === props.request.account_id)));
const feeCategories = computed(() => props.categories
  .filter(c => c.type === 'outcome' && !c.retired && !['unclassified', 'conversion'].includes(c.activity))
  .sort((a, b) => Number(!/комисс/i.test(a.name)) - Number(!/комисс/i.test(b.name)) || a.name.localeCompare(b.name)));

const form = ref({
  date: tashkentToday(), from_account_id: null, to_account_id: props.request?.account_id ?? null,
  uzs_amount: '', rate: '', currency_amount: '', fee_amount: '', fee_category_id: null, reference: '', note: '',
});
watch(sources, list => { if (!form.value.from_account_id && list.length) form.value.from_account_id = list[0].id; }, {immediate: true});
watch(targets, list => { if (!form.value.to_account_id && list.length) form.value.to_account_id = list[0].id; }, {immediate: true});
watch(feeCategories, list => { if (!form.value.fee_category_id && list.length) form.value.fee_category_id = list[0].id; }, {immediate: true});

const target = computed(() => props.accounts.find(a => a.id === form.value.to_account_id) || null);
const source = computed(() => props.accounts.find(a => a.id === form.value.from_account_id) || null);
const currency = computed(() => target.value?.currency || props.request?.currency || 'USD');

// Валюта считается по курсу, пока пользователь не впишет сумму сам (банк мог зачислить чуть иначе).
const manualCurrency = ref(false);
const preview = computed(() => conversionPreview(form.value.uzs_amount, form.value.rate));
watch(() => preview.value.currency, value => { if (!manualCurrency.value) form.value.currency_amount = value || ''; });
function typedCurrency(value) { form.value.currency_amount = value; manualCurrency.value = String(value ?? '').trim() !== ''; }

const hasFee = computed(() => (units(form.value.fee_amount) ?? 0n) > 0n);
const credited = computed(() => units(form.value.currency_amount));
const ready = computed(() => form.value.from_account_id && form.value.to_account_id && units(form.value.uzs_amount) > 0n
  && ((credited.value ?? 0n) > 0n || !preview.value.error) && (!hasFee.value || form.value.fee_category_id));

async function submit() {
  if (busy.value) return;
  if (!ready.value) { error.value = preview.value.error || N_('Заполните счёт, сумму и курс.'); return; }
  busy.value = true; emit('busy', true); error.value = '';
  const body = {date: form.value.date, from_account_id: form.value.from_account_id, to_account_id: form.value.to_account_id,
    uzs_amount: plainAmount(form.value.uzs_amount), rate: String(form.value.rate || '').trim(),
    currency_amount: String(form.value.currency_amount || '').trim() ? plainAmount(form.value.currency_amount) : '',
    fee_amount: hasFee.value ? plainAmount(form.value.fee_amount) : '', fee_category_id: hasFee.value ? form.value.fee_category_id : null,
    reference: form.value.reference, note: form.value.note, request_id: props.request?.id ?? null};
  try {
    const result = await props.api('/api/conversions', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (alive) emit('done', result);
  } catch (e) { if (alive) error.value = e.message; }
  finally { if (alive) { busy.value = false; emit('busy', false); } }
}
onUnmounted(() => { alive = false; emit('busy', false); });
</script>

<template>
  <form class="conversion-form" @submit.prevent="submit">
    <p v-if="request" class="sub">{{ tx('Валюта придёт на счёт заявки {number}: «{account}».', {number: request.number, account: request.account}) }}</p>
    <div class="form-grid">
      <label>{{ tx('Со счёта (сумы)') }}<select v-model="form.from_account_id" required :disabled="busy">
        <option v-for="a in sources" :key="a.id" :value="a.id">{{ a.name }}</option></select>
        <small v-if="!sources.length" class="field-error">{{ tx('Нет сумового банковского счёта.') }}</small></label>
      <label>{{ tx('Сумма, сум') }}<MoneyInput v-model="form.uzs_amount" required :disabled="busy" :placeholder="tx('Например, 128 000 000')" /></label>
      <label>{{ tx('Курс, сумов за 1 {currency}', {currency}) }}<input v-model="form.rate" inputmode="decimal" :disabled="busy" :placeholder="tx('Например, 12 800')"></label>
      <label>{{ tx('На валютный счёт') }}<select v-model="form.to_account_id" required :disabled="busy || !!request">
        <option v-for="a in targets" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select>
        <small v-if="!targets.length" class="field-error">{{ tx('Нет валютного банковского счёта.') }}</small></label>
      <label>{{ tx('Придёт, {currency}', {currency}) }}<MoneyInput :model-value="form.currency_amount" :disabled="busy" @update:model-value="typedCurrency" />
        <small class="sub">{{ manualCurrency ? tx('Сумма вписана вручную.') : tx('Считается по курсу; можно поправить.') }}</small></label>
      <label>{{ tx('Дата') }}<input v-model="form.date" type="date" :max="tashkentToday()" required :disabled="busy"></label>
      <label>{{ tx('Комиссия банка, сум (необязательно)') }}<MoneyInput v-model="form.fee_amount" :disabled="busy" /></label>
      <label v-if="hasFee">{{ tx('Статья комиссии') }}<select v-model="form.fee_category_id" required :disabled="busy">
        <option v-for="c in feeCategories" :key="c.id" :value="c.id">{{ c.name }}</option></select></label>
      <label>{{ tx('Номер документа банка (необязательно)') }}<input v-model="form.reference" maxlength="120" :disabled="busy"></label>
      <label class="wide">{{ tx('Комментарий (необязательно)') }}<textarea v-model="form.note" maxlength="1000" rows="2" :disabled="busy"></textarea></label>
    </div>
    <p v-if="ready" class="notice conversion-sum" aria-live="polite">{{ tx('Со счёта «{source}» уйдёт {uzs} сум{fee} → на счёт «{target}» придёт {amount} {currency}.', {
      source: source?.name || '', uzs: shown(form.uzs_amount, 'UZS'), target: target?.name || '', currency,
      amount: shown(form.currency_amount || preview.currency || '0', currency),
      fee: hasFee ? tx(' и комиссия {fee} сум', {fee: shown(form.fee_amount, 'UZS')}) : ''}) }}</p>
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
