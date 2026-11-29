<script setup>
// Валютная заявка: сколько валюты нужно, сколько уже куплено конвертацией, и кнопка «Конвертация».
// Оплата поставщику — обычный «Факт оплаты» заявки. Ошибочную конвертацию отменяет руководство (can_cancel).
import {ref, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {positive, dateRu, shown} from './treasury.js';
import ConversionForm from '../conversion/ConversionForm.vue';
import {tashkentToday} from './cashFunding.js';

const props = defineProps({api: {type: Function, required: true}, request: {type: Object, required: true}, fx: {type: Object, required: true},
  money: {type: Function, required: true}, accounts: {type: Array, default: () => []}, categories: {type: Array, default: () => []}});
const emit = defineEmits(['busy', 'changed']);
const open = ref(false), notice = ref(''), error = ref(''), busy = ref(false);
const cancelling = ref(null), reason = ref('');
// 2.39.0: заявку перевели в валюту на проверке; «Вернуть в сумы» — там же, до финансового директора.
const reverting = ref(false);
// Сумы прежней (2.37) конвертации на блочном счёте: возврат на расчётный счёт руководством.
const returning = ref(false), legacyForm = ref({date: tashkentToday(), reason: ''});
let alive = true;

function working(value) { busy.value = value; emit('busy', value); }
function done(result) {
  open.value = false;
  const left = result?.fx?.missing;
  notice.value = positive(left) ? N_('Конвертация проведена. Валюты пока не хватает: проведите ещё одну конвертацию, затем оплачивайте заявку.')
    : N_('Конвертация проведена: валюта пришла на счёт заявки. Теперь заявку можно оплатить кнопкой «Факт оплаты».');
  emit('changed', result);
}
// Открытая заявка ещё ждёт валюту; оплаченная — уже оплачена; у снятой или отклонённой отметки нет.
const OPEN = ['draft', 'pending', 'approved', 'returned'];
function startCancel(conversion) { cancelling.value = conversion; reason.value = ''; notice.value = ''; error.value = ''; open.value = false; }
async function cancel() {
  if (busy.value || !cancelling.value) return;
  working(true); error.value = '';
  try {
    const result = await props.api(`/api/treasury/requests/${props.fx.request_id}/conversions/${cancelling.value.id}/cancel`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({version: cancelling.value.version, reason: reason.value})});
    if (!alive) return;
    cancelling.value = null;
    notice.value = N_('Конвертация отменена: операции сторнированы исходной датой.');
    emit('changed', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    if ([409, 428].includes(e.status)) emit('changed');
  } finally { if (alive) working(false); }
}
async function revertPlan() {
  if (busy.value) return;
  working(true); error.value = ''; notice.value = '';
  try {
    const result = await props.api(`/api/treasury/requests/${props.fx.request_id}/currency-plan/cancel`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({version: props.request.version})});
    if (!alive) return;
    reverting.value = false;
    emit('changed', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    if ([409, 428].includes(e.status)) emit('changed');
  } finally { if (alive) working(false); }
}
async function legacyReturn() {
  if (busy.value) return;
  working(true); error.value = '';
  try {
    const result = await props.api(`/api/treasury/requests/${props.fx.request_id}/legacy-return`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({request_version: props.request.version, date: legacyForm.value.date, reason: legacyForm.value.reason})});
    if (!alive) return;
    returning.value = false;
    notice.value = N_('Сумы возвращены с блочного счёта на расчётный счёт.');
    emit('changed', result);
  } catch (e) {
    if (!alive) return;
    error.value = e.message;
    if ([409, 428].includes(e.status)) emit('changed');
  } finally { if (alive) working(false); }
}
// Обновлённые данные без этой конвертации (её уже отменили) или без права отмены закрывают форму отмены:
// иначе кнопка «Конвертация» осталась бы скрытой.
watch(() => props.fx, fx => {
  if (cancelling.value && !(fx.can_cancel && fx.conversions.some(c => c.id === cancelling.value.id))) cancelling.value = null;
});
onUnmounted(() => { alive = false; emit('busy', false); });
</script>

<template>
  <section class="treasury-panel" :aria-label="tx('Конвертация под заявку')">
    <div class="panel-head"><h3>{{ tx('Конвертация под заявку') }}</h3>
      <span v-if="request.status === 'paid'" class="pill good">{{ tx('Заявка оплачена') }}</span>
      <span v-else-if="OPEN.includes(request.status)" class="pill" :class="positive(fx.missing) ? 'warn' : 'good'">{{ positive(fx.missing) ? tx('Не хватает {value} {currency}', {value: shown(fx.missing, fx.currency), currency: fx.currency}) : tx('Валюта куплена') }}</span></div>
    <div class="treasury-tiles">
      <div class="tile"><div class="k">{{ tx('Нужно по заявке') }}</div><div class="v num">{{ shown(fx.amount, fx.currency) }} <small>{{ fx.currency }}</small></div></div>
      <div class="tile"><div class="k">{{ tx('Куплено конвертацией') }}</div><div class="v num">{{ shown(fx.bought, fx.currency) }} <small>{{ fx.currency }}</small></div></div>
    </div>
    <div v-if="fx.plan" class="plan-line">
      <p class="sub"><template v-if="fx.plan.rate">{{ tx('Переведена в валюту на проверке: {uzs} сум по курсу {rate} · со счёта «{account}»', {uzs: shown(fx.plan.uzs_amount, 'UZS'), rate: shown(fx.plan.rate, 'UZS'), account: fx.plan.from_account}) }}</template><template v-else>{{ tx('Переведена в валюту на проверке из {uzs} сум', {uzs: shown(fx.plan.uzs_amount, 'UZS')}) }}</template><template v-if="fx.plan.by"> · {{ fx.plan.by }}<template v-if="fx.plan.at">, {{ dateRu(fx.plan.at) }}</template></template></p>
      <button v-if="fx.plan.can_revert && !reverting" type="button" class="ghost tiny" :disabled="busy" @click="reverting = true; notice = ''; error = ''">{{ tx('Вернуть в сумы') }}</button>
      <div v-if="reverting && fx.plan.can_revert" class="treasury-action">
        <p class="notice">{{ tx('Заявка снова станет сумовой: {uzs} сум со счёта «{account}».', {uzs: shown(fx.plan.uzs_amount, 'UZS'), account: fx.plan.from_account}) }}</p>
        <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="reverting = false">{{ tx('Назад') }}</button>
          <button type="button" :disabled="busy" @click="revertPlan">{{ tx('Вернуть в сумы') }}</button></div>
      </div>
    </div>
    <p v-if="fx.legacy_bought" class="sub">{{ tx('Из них {value} {currency} куплено конвертацией версии 2.37 (через блочный счёт).', {value: shown(fx.legacy_bought, fx.currency), currency: fx.currency}) }}</p>
    <ul v-if="fx.conversions.length" class="fx-list">
      <li v-for="c in fx.conversions" :key="c.id">
        <span>{{ dateRu(c.date) }}<template v-if="c.uzs_amount"> · {{ shown(c.uzs_amount, 'UZS') }} UZS → </template><template v-else> · </template><b class="num">{{ shown(c.currency_amount, c.currency) }} {{ c.currency }}</b></span>
        <small v-if="c.rate" class="sub">{{ tx('курс {rate}', {rate: shown(c.rate, 'UZS')}) }}<template v-if="c.fee_amount && positive(c.fee_amount)"> · {{ tx('комиссия {fee} UZS', {fee: shown(c.fee_amount, 'UZS')}) }}</template> · {{ c.from_account }}</small>
        <button v-if="fx.can_cancel && cancelling?.id !== c.id" type="button" class="ghost tiny" :disabled="busy" @click="startCancel(c)">{{ tx('Отменить') }}</button>
      </li>
    </ul>
    <form v-if="cancelling && fx.can_cancel" class="treasury-action" @submit.prevent="cancel">
      <p class="notice">{{ tx('Только для ошибки ввода: сумы, валюта и комиссия этой конвертации сторнируются исходной датой.') }}</p>
      <label class="wide">{{ tx('Причина отмены (не менее 10 символов)') }}<textarea v-model="reason" minlength="10" maxlength="1000" required :disabled="busy"></textarea></label>
      <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="cancelling = null">{{ tx('Назад') }}</button>
        <button type="submit" :disabled="busy">{{ tx('Отменить конвертацию') }}</button></div>
    </form>
    <p v-if="notice" class="notice" role="status">{{ tx(notice) }}</p>
    <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
    <div v-if="fx.legacy" class="legacy-block" role="status">
      <p class="warning">{{ tx('По прежней конвертации (версия 2.37) на блочном счёте остались {value} сум. Пока их не вернут, заявку нельзя закрыть или удалить.', {value: shown(fx.legacy.leftover, 'UZS')}) }}</p>
      <button v-if="fx.legacy.can_return && !returning" type="button" class="secondary" :disabled="busy" @click="returning = true; legacyForm = {date: tashkentToday(), reason: ''}; notice = ''; error = ''">{{ tx('Вернуть сумы на расчётный счёт') }}</button>
      <form v-if="returning && fx.legacy.can_return" class="treasury-action legacy-form" @submit.prevent="legacyReturn">
        <label>{{ tx('Дата возврата по банку') }}<input v-model="legacyForm.date" type="date" :max="tashkentToday()" required :disabled="busy"></label>
        <label>{{ tx('Причина (не менее 10 символов)') }}<textarea v-model="legacyForm.reason" minlength="10" maxlength="1000" required :disabled="busy"></textarea></label>
        <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="returning = false">{{ tx('Назад') }}</button>
          <button type="submit" :disabled="busy">{{ tx('Вернуть сумы') }}</button></div>
      </form>
    </div>
    <p v-if="fx.convert_after_approval" class="sub">{{ tx('Купить валюту под заявку можно после её утверждения.') }}</p>
    <div v-if="fx.can_convert && !open && !cancelling" class="actions">
      <button type="button" :class="{secondary: !positive(fx.missing)}" :disabled="busy" @click="open = true; notice = ''; error = ''">{{ tx('Конвертация') }}</button>
    </div>
    <div v-if="open && fx.can_convert" class="treasury-action">
      <h4>{{ tx('Конвертация сумов в {currency}', {currency: fx.currency}) }}</h4>
      <ConversionForm :api="api" :accounts="accounts" :categories="categories"
        :request="{id: fx.request_id, version: request.version, number: fx.number, account: fx.account, currency: fx.currency, amount: fx.amount, bought: fx.bought, plan: fx.plan}"
        @close="open = false" @done="done" @busy="working" @stale="emit('changed')" />
    </div>
  </section>
</template>

<style scoped>
.treasury-panel{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--surface-muted);margin:16px 0;min-width:0}
.panel-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}.panel-head h3{margin:0}
.treasury-tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}
.treasury-tiles .tile{background:var(--surface);border:1px solid var(--line);border-radius:12px}.treasury-tiles .v{font-size:20px}
.fx-list{list-style:none;margin:0 0 10px;padding:0;display:grid;gap:6px}
.fx-list li{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 12px;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:var(--surface);font-size:13px}
.treasury-action{margin-top:14px;padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--surface);min-width:0}.treasury-action h4{margin:0 0 12px}
.treasury-panel button{max-width:100%;white-space:normal}
.treasury-action label{display:grid;gap:6px}
.plan-line{display:grid;gap:8px;margin:0 0 10px}.plan-line .sub{margin:0}.plan-line button{justify-self:start}
.legacy-block{display:grid;gap:8px;margin:10px 0}.legacy-block .warning{margin:0}
@media(max-width:520px){.treasury-panel{padding:12px}}
</style>
