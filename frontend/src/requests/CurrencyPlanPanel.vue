<script setup>
// 2.39.0: сумовая банковская заявка на проверке расчётного бухгалтера. «Конвертировать» переводит её в валюту:
// бухгалтер сам вписывает курс банка и выбирает валютный счёт; сумма заявки = сумы ÷ курс. Финансовый директор
// и директор утверждают уже валютную сумму. Деньги не двигаются — валюту покупают после утверждения.
// Расчёт здесь только подсказка: сервер повторяет его (app/treasury_plan.py).
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {ambiguousRate, conversionPreview, rateTooLow, shown} from './treasury.js';

const props = defineProps({api: {type: Function, required: true}, request: {type: Object, required: true}, uzs: {type: Object, required: true}});
const emit = defineEmits(['busy', 'changed']);
const open = ref(false), busy = ref(false), error = ref('');
const form = ref({to_account_id: null, rate: ''});
let alive = true;

watch(() => props.uzs.accounts, list => {
  if (!list.some(a => a.id === form.value.to_account_id)) form.value.to_account_id = list[0]?.id ?? null;
}, {immediate: true});
const target = computed(() => props.uzs.accounts.find(a => a.id === form.value.to_account_id) || null);
const currency = computed(() => target.value?.currency || 'USD');
const preview = computed(() => conversionPreview(props.uzs.amount, form.value.rate));
const lowRate = computed(() => rateTooLow(form.value.rate));
const ready = computed(() => Boolean(target.value && preview.value.currency && !lowRate.value));

function start() { open.value = true; error.value = ''; }
async function submit() {
  if (busy.value) return;
  if (!ready.value) { error.value = preview.value.error || N_('Выберите валютный счёт и впишите курс банка.'); return; }
  busy.value = true; emit('busy', true); error.value = '';
  try {
    const result = await props.api(`/api/treasury/requests/${props.request.id}/currency-plan`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({version: props.request.version, to_account_id: form.value.to_account_id, rate: String(form.value.rate).trim()})});
    if (!alive) return;
    open.value = false;
    emit('changed', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    if ([409, 428].includes(e.status)) emit('changed');
  } finally { if (alive) { busy.value = false; emit('busy', false); } }
}
onUnmounted(() => { alive = false; emit('busy', false); });
</script>

<template>
  <section class="treasury-panel" :aria-label="tx('Валюта оплаты')">
    <div class="panel-head"><h3>{{ tx('Валюта оплаты') }}</h3></div>
    <p class="sub">{{ tx('Если поставщику платят в долларах или евро, переведите заявку в валюту до передачи финансовому директору: финансовый директор и директор утвердят сумму в валюте.') }}</p>
    <p v-if="!uzs.accounts.length" class="warning">{{ tx('Нет валютного банковского счёта. Добавьте его в «Банк и касса».') }}</p>
    <div v-else-if="!open" class="actions"><button type="button" :disabled="busy" @click="start">{{ tx('Конвертировать') }}</button></div>
    <form v-if="open && uzs.accounts.length" class="treasury-action" @submit.prevent="submit">
      <div class="form-grid">
        <label>{{ tx('Сумма заявки, сум') }}<input :value="shown(uzs.amount, 'UZS')" disabled></label>
        <label>{{ tx('Валютный счёт') }}<select v-model="form.to_account_id" required :disabled="busy">
          <option v-for="a in uzs.accounts" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select></label>
        <label>{{ tx('Курс банка, сумов за 1 {currency}', {currency}) }}<input v-model="form.rate" inputmode="decimal" required :disabled="busy" :placeholder="tx('Например, 12 800')"></label>
        <label>{{ tx('Сумма заявки, {currency}', {currency}) }}<input :value="preview.currency ? shown(preview.currency, currency) : ''" disabled></label>
      </div>
      <p v-if="ambiguousRate(form.rate)" class="warning" role="status">{{ tx('Курс с запятой перед тремя цифрами неоднозначен. Напишите его как 12 800 или 12800,50.') }}</p>
      <p v-else-if="lowRate" class="warning" role="status">{{ tx('Курс — сколько сумов стоит 1 единица валюты; меньше 100 сумов он не бывает. Проверьте курс: «12.800» пишут как 12 800.') }}</p>
      <p v-if="ready" class="notice plan-sum" aria-live="polite">{{ tx('Заявка станет валютной: {uzs} сум ÷ {rate} = {amount} {currency} на счёт «{account}». Финансовый директор и директор утвердят сумму в {currency}.', {
        uzs: shown(uzs.amount, 'UZS'), rate: String(form.rate).trim(), amount: shown(preview.currency, currency), currency, account: target?.name || ''}) }}</p>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="open = false">{{ tx('Отмена') }}</button>
        <button type="submit" :disabled="busy || !ready">{{ busy ? tx('Переводим…') : tx('Конвертировать') }}</button></div>
    </form>
  </section>
</template>

<style scoped>
.treasury-panel{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--surface-muted);margin:16px 0;min-width:0;display:grid;gap:10px}
.panel-head h3{margin:0}
.treasury-action{padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--surface);min-width:0}
.treasury-action label{display:grid;gap:6px}
.treasury-panel button{max-width:100%;white-space:normal}
.plan-sum{font-weight:600}
.sub,.warning{margin:0}
@media(max-width:520px){.treasury-panel{padding:12px}.treasury-action .form-grid{grid-template-columns:minmax(0,1fr)}}
</style>
