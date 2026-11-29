<script setup>
// 2.40.0: «Сменить банк оплаты» в карточке утверждённой заявки со старого банка (карточка счёта скрыта).
// Меняется только счёт оплаты: сумма, получатель, статья, дата и согласования остаются.
import {ref, computed, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {bankTargets, requestSource} from './paymentAccount.js';

const props = defineProps({
  api: {type: Function, required: true},
  request: {type: Object, required: true},
  accounts: {type: Array, default: () => []},
});
const emit = defineEmits(['busy', 'done', 'cancel', 'stale']);
const targets = computed(() => bankTargets(props.accounts, requestSource(props.request), props.request.date));
const form = ref({account_id: targets.value[0]?.id ?? null, reason: ''});
const busy = ref(false), error = ref('');
let alive = true;

async function submit() {
  if (busy.value) return;
  error.value = '';
  if (!targets.value.some(a => a.id === form.value.account_id)) { error.value = N_('Выберите новый банк.'); return; }
  if (form.value.reason.trim().length < 10) { error.value = N_('Укажите причину не короче 10 символов.'); return; }
  busy.value = true; emit('busy', true);
  try {
    const result = await props.api(`/api/requests/${props.request.id}/payment-account`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({version: props.request.version, account_id: form.value.account_id, reason: form.value.reason.trim()})});
    if (alive) emit('done', result);
  } catch (e) {
    if (!alive) return;
    // Заявка изменилась или сервер отказал по деньгам и выпискам: карточка перечитывается и показывает причину.
    if ([409, 428].includes(e.status)) emit('stale', e.message);
    else error.value = e.message;
  } finally { if (alive) { busy.value = false; emit('busy', false); } }
}
onUnmounted(() => { alive = false; });
</script>

<template>
  <form class="card pay-bank" :aria-label="tx('Сменить банк оплаты')" @submit.prevent="submit">
    <h3>{{ tx('Сменить банк оплаты') }}</h3>
    <p class="sub">{{ tx('Сумма, получатель, статья, дата и согласования не меняются. Меняется только счёт, с которого платят.') }}</p>
    <p class="warning">{{ tx('Резерв заявки перейдёт на новый счёт. Проверьте, что там хватает денег.') }}</p>
    <p v-if="!targets.length" class="warning" role="status">{{ tx('Нет действующего банковского счёта в {currency} этой компании.', {currency: request.currency}) }}</p>
    <div v-else class="form-grid">
      <label>{{ tx('Новый банк') }}<select v-model="form.account_id" required :disabled="busy">
        <option v-for="a in targets" :key="a.id" :value="a.id">{{ a.name }} · {{ a.currency }}</option></select></label>
      <label class="wide">{{ tx('Причина (не короче 10 символов)') }}<textarea v-model="form.reason" minlength="10" maxlength="1000" required :disabled="busy"></textarea></label>
    </div>
    <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="emit('cancel')">{{ tx('Отмена') }}</button>
      <button type="submit" :disabled="busy || !targets.length">{{ busy ? tx('Сохраняем…') : tx('Сменить банк') }}</button></div>
  </form>
</template>

<style scoped>
.pay-bank{display:grid;gap:10px;margin:16px 0;min-width:0}
.pay-bank h3,.pay-bank p{margin:0}
.pay-bank label{display:grid;gap:6px}
@media(max-width:520px){.pay-bank .form-grid{grid-template-columns:minmax(0,1fr)}}
</style>
