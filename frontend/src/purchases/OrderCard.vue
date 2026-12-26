<script setup>
// Карточка заказа: строки, приёмка, оплата по связанным заявкам и действия, которые разрешил сервер.
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {formatCents, toCents} from '../overview/format.js';
import {STATUS as REQUEST_STATUS} from '../requests/workflow.js';
import {vFirstField} from '../stock/fields.js';
import {MIN_REASON, ORDER_STATUS, PAYMENT_STATE, PILL, dateText, qtyText} from '../stock/labels.js';
import {useServer} from '../stock/useServer.js';

const ACTIONS = {
  confirm: {label: N_('Подтвердить заказ'), done: N_('Заказ подтверждён: его ждут на складе.')},
  draft: {label: N_('Вернуть в черновик'), done: N_('Заказ снова черновик.')},
  cancel: {label: N_('Отменить заказ'), done: N_('Заказ отменён.')},
  close: {label: N_('Закрыть с недопоставкой'), done: N_('Заказ закрыт. К оплате остаётся только принятый товар.')},
  resume: {label: N_('Снова ждать товар'), done: N_('Заказ снова ждёт товар.')},
};
// Шаги, для которых сервер хранит причину.
const STEPS = {cancel: ORDER_STATUS.cancelled, close: ORDER_STATUS.closed, resume: N_('Снова ждали товар')};
const props = defineProps({api: Function, id: Number, refresh: Number, canOpenRequest: Boolean});
const emit = defineEmits(['close', 'edit', 'open-request', 'create-request', 'editing', 'acted']);
const {busy, saving, error, read, send} = useServer(props);
const card = ref(null), draft = ref(null), done = ref(null);
const path = `/api/purchases/orders/${props.id}`;
const money = (value, currency = card.value.currency) => formatCents(toCents(value), currency) + ' ' + currency;
const pay = computed(() => card.value.payment);
// Остаток частично оплаченной заявки: у отменённого заказа его платить уже не нужно.
const unpaid = computed(() => {
  const n = toCents(pay.value.asked) - toCents(pay.value.paid);
  return n ? formatCents(n, card.value.currency) + ' ' + card.value.currency : '';
});

async function load() {
  const answer = await read(path);
  if (answer) card.value = answer;
}
async function write(method, url, body, text, number) {
  done.value = null;
  emit('acted'); // сообщение о предыдущем шаге уже не к месту
  const answer = await send(method, url, body);
  if (!answer) return;
  card.value = answer;
  draft.value = null;
  done.value = {text, number};
}
// Причину спрашивают там же, где её требует сервер.
function act(action) {
  done.value = null;
  if (['close', 'resume'].includes(action) || action === 'cancel' && card.value.status === 'confirmed') draft.value = {action, reason: ''};
  else apply(action);
}
const apply = (action, reason = '') => write('POST', path + '/status', {action, reason, version: card.value.version}, ACTIONS[action].done);
const link = () => write('POST', path + '/payments', {request: draft.value.request}, N_('Заявка связана с заказом.'));
const unlink = (item, reason = '') => write('DELETE', `${path}/payments/${item.id}`, {reason}, N_('Заявка {number} убрана из заказа. Сама заявка не изменилась.'), item.number);
// Оплаченную заявку убирают только с причиной: без неё сумму заказа можно запросить ещё раз.
const remove = item => toCents(item.paid) ? draft.value = {unlink: item, reason: ''} : unlink(item);
watch(() => props.refresh, load, {immediate: true});
watch(draft, value => {
  error.value = ''; // прежний отказ относился к другой форме
  emit('editing', !!value);
});
onUnmounted(() => emit('editing', false));
</script>
<template>
  <div class="tb"><button type="button" class="ghost" @click="emit('close')">← {{ tx('Назад') }}</button></div>
  <p v-if="error" class="error stock-said" role="alert">{{ tx(error) }}</p>
  <p v-if="done" class="notice stock-said" role="status">{{ tx(done.text, {number: done.number}) }}</p>
  <div v-if="busy && !card" class="loading" role="status">{{ tx('Загрузка данных…') }}</div>
  <div v-if="card" class="stock-cards">
    <section class="card">
      <div class="card-h"><div><h2>{{ tx('Заказ № {number}', {number: card.number}) }}</h2><small>{{ card.supplier }}{{ card.supplier_inn ? ' · ' + tx('ИНН') + ' ' + card.supplier_inn : '' }}</small></div>
        <span class="pill" :class="PILL[card.status]">{{ tx(ORDER_STATUS[card.status]) }}</span></div>
      <div class="card-b">
        <div class="kv">
          <div><small>{{ tx('Сумма заказа') }}</small><b>{{ money(card.total) }}</b></div>
          <div><small>{{ tx('Дата заказа') }}</small><b>{{ dateText(card.order_date) }}</b></div>
          <div><small>{{ tx('Когда ждём поставку') }}</small><b>{{ dateText(card.expected_date) }}</b><small v-if="card.overdue" class="neg">{{ tx('Срок поставки прошёл') }}</small></div>
          <div><small>{{ tx('Автор') }}</small><b>{{ card.author }}</b></div>
          <div v-if="card.note"><small>{{ tx('Примечание') }}</small><b>{{ card.note }}</b></div>
        </div>
        <ul v-if="card.reasons.length" class="stock-list stock-gap"><li v-for="(x, i) in card.reasons" :key="i"><b>{{ tx(STEPS[x.action]) }}</b> · {{ dateText(x.date) }} · {{ x.reason }}</li></ul>
        <form v-if="draft?.action" v-first-field class="doc-line" @submit.prevent="apply(draft.action, draft.reason)">
          <h3>{{ tx(ACTIONS[draft.action].label) }}</h3>
          <p v-if="draft.action === 'close'" class="sub">{{ tx('Больше товара по заказу не ждём. Оплатить нужно будет только принятое.') }}</p>
          <label>{{ tx('Причина (не менее 10 символов)') }}<textarea v-model="draft.reason" required :minlength="MIN_REASON" maxlength="400"></textarea></label>
          <div class="form-actions"><button type="button" class="secondary" :disabled="saving" @click="draft = null">{{ tx('Назад') }}</button><button :disabled="busy">{{ saving ? tx('Сохраняем…') : tx(ACTIONS[draft.action].label) }}</button></div>
        </form>
        <div v-else-if="card.actions.length" class="actions">
          <template v-for="action in card.actions" :key="action">
            <button v-if="action === 'edit'" type="button" class="secondary" :disabled="busy" @click="emit('edit', card)">{{ tx('Изменить') }}</button>
            <button v-else type="button" :class="{secondary: action !== 'confirm'}" :disabled="busy" @click="act(action)">{{ tx(ACTIONS[action].label) }}</button>
          </template>
        </div>
        <p v-if="card.waiting_request" class="sub stock-gap">{{ tx('Чтобы изменить или отменить заказ, сначала закройте заявку {number} без оплаты или уберите её из заказа.', {number: card.waiting_request}) }}</p>
        <p v-if="card.status === 'confirmed'" class="sub stock-gap">{{ tx('Приход по этому заказу проводят в разделе «Склад».') }}</p>
      </div>
    </section>

    <section class="card">
      <div class="card-h"><h2>{{ tx('Товары') }}</h2></div>
      <div class="card-b"><div class="rsp-wrap table-scroll"><table class="rsp">
        <thead><tr><th>{{ tx('Товар') }}</th><th class="num">{{ tx('Заказано') }}</th><th class="num">{{ tx('Цена с НДС') }}</th><th class="num">{{ tx('Сумма') }}</th><th class="num">{{ tx('Принято') }}</th><th class="num">{{ tx('Осталось принять') }}</th></tr></thead>
        <tbody><tr v-for="(x, i) in card.lines" :key="x.id">
          <td :data-l="tx('Товар')"><b>{{ i + 1 }}. {{ x.name }}</b><small>{{ [x.sku, x.manufacturer].filter(Boolean).join(' · ') }}</small></td>
          <td class="num" :data-l="tx('Заказано')">{{ qtyText(x.quantity) }} {{ tx(x.unit) }}</td>
          <td class="num" :data-l="tx('Цена с НДС')">{{ money(x.price) }}</td>
          <td class="num" :data-l="tx('Сумма')"><b>{{ money(x.amount) }}</b></td>
          <td class="num" :data-l="tx('Принято')">{{ qtyText(x.received) }} {{ tx(x.unit) }}</td>
          <td class="num" :data-l="tx('Осталось принять')">{{ qtyText(x.left) }} {{ tx(x.unit) }}</td>
        </tr></tbody>
      </table></div>
      <template v-if="card.receipts.length">
        <h3 class="stock-gap">{{ tx('Приходы по заказу') }}</h3>
        <ul class="stock-list"><li v-for="r in card.receipts" :key="r.id">{{ tx('Приход № {number}', {number: r.number}) }} · {{ dateText(r.date) }} · {{ tx('накладная {reference}', {reference: r.reference}) }}<span v-if="r.reversed_by" class="neg"> · {{ tx('Отменён документом № {number}', {number: r.reversed_by}) }}</span></li></ul>
      </template></div>
    </section>

    <section class="card">
      <div class="card-h"><h2>{{ tx('Оплата') }}</h2><span class="pill" :class="PILL[pay.state]">{{ tx(PAYMENT_STATE[pay.state]) }}</span></div>
      <div class="card-b">
        <p class="sub">{{ tx('Заявку согласуют и оплачивают в разделе «Заявки». Автор заявки этого сделать не может.') }}</p>
        <div class="kv">
          <div><small>{{ tx('К оплате по заказу') }}</small><b>{{ money(pay.payable) }}</b></div>
          <div><small>{{ tx('Запрошено заявками') }}</small><b>{{ money(pay.asked) }}</b></div>
          <div><small>{{ tx('Оплачено') }}</small><b>{{ money(pay.paid) }}</b></div>
          <div v-if="!pay.foreign.length"><small>{{ tx('Ещё не запрошено') }}</small><b>{{ money(pay.left) }}</b></div>
        </div>
        <p v-if="card.status === 'cancelled' && toCents(pay.paid)" class="error">{{ tx('Заказ отменён, а поставщику уже оплачено {amount}. Верните деньги или зачтите их в другом заказе.', {amount: money(pay.paid)}) }}</p>
        <p v-else-if="card.status !== 'cancelled' && toCents(pay.over)" class="error">{{ tx('Запрошено больше суммы заказа на {amount}. Проверьте заявки.', {amount: money(pay.over)}) }}</p>
        <p v-if="card.status === 'cancelled' && unpaid" class="error">{{ tx('Заказ отменён, но по его заявкам ещё не оплачено {amount}. Предупредите бухгалтера, чтобы этот остаток не оплатили.', {amount: unpaid}) }}</p>
        <p v-for="x in pay.foreign" :key="x.currency" class="form-note">{{ tx('Запрошено в другой валюте: {amount}. С суммой заказа не складывается.', {amount: money(x.amount, x.currency)}) }}</p>
        <div v-if="pay.items.length" class="rsp-wrap table-scroll"><table class="rsp">
          <thead><tr><th>{{ tx('Заявка') }}</th><th class="num">{{ tx('Сумма') }}</th><th class="num">{{ tx('Оплачено') }}</th><th>{{ tx('Состояние') }}</th><th></th></tr></thead>
          <tbody><tr v-for="x in pay.items" :key="x.id">
            <td :data-l="tx('Заявка')"><b>{{ x.number }}</b><small v-if="x.date">{{ tx('оплатить {date}', {date: dateText(x.date)}) }}</small><small v-if="x.other_party" class="neg">{{ tx('Получатель другой: {name}', {name: x.other_party}) }}</small><small v-if="x.topup" class="neg">{{ tx('Стала пополнением кассы и в сумму заказа не входит') }}</small></td>
            <td class="num" :data-l="tx('Сумма')">{{ money(x.amount, x.currency) }}</td>
            <td class="num" :data-l="tx('Оплачено')">{{ money(x.paid, x.currency) }}</td>
            <td :data-l="tx('Состояние')">{{ x.status === 'deleted' ? tx('Удалена') : tx(REQUEST_STATUS[x.status] || x.status) }}</td>
            <td data-l=""><div class="actions"><button v-if="x.can_open && canOpenRequest" type="button" class="secondary tiny" @click="emit('open-request', x)">{{ tx('Открыть заявку') }}</button><button v-if="x.can_remove" type="button" class="ghost tiny" :disabled="busy" :aria-label="tx('Убрать заявку {number} из заказа', {number: x.number})" @click="remove(x)">{{ tx('Убрать из заказа') }}</button></div></td>
          </tr></tbody>
        </table></div>
        <p v-if="pay.removed" class="sub">{{ tx('Закрыто без оплаты и удалено заявок: {n}.', {n: pay.removed}) }}</p>
        <form v-if="draft?.unlink" v-first-field class="doc-line" @submit.prevent="unlink(draft.unlink, draft.reason)">
          <h3>{{ tx('Убрать заявку {number} из заказа', {number: draft.unlink.number}) }}</h3>
          <p class="sub">{{ tx('По этой заявке уже прошла оплата. Когда вы её уберёте, сумму заказа можно будет запросить ещё раз.') }}{{ draft.unlink.status === 'deleted' ? ' ' + tx('Заявка удалена, поэтому вернуть её в заказ не получится.') : '' }}</p>
          <label>{{ tx('Причина (не менее 10 символов)') }}<textarea v-model="draft.reason" required :minlength="MIN_REASON" maxlength="400"></textarea></label>
          <div class="form-actions"><button type="button" class="secondary" :disabled="saving" @click="draft = null">{{ tx('Назад') }}</button><button :disabled="busy">{{ saving ? tx('Сохраняем…') : tx('Убрать из заказа') }}</button></div>
        </form>
        <form v-else-if="draft && !draft.action" v-first-field class="doc-line" @submit.prevent="link">
          <label>{{ tx('Номер заявки') }}<input v-model="draft.request" required maxlength="20" placeholder="CF-00012" autocomplete="off"></label>
          <div class="form-actions"><button type="button" class="secondary" :disabled="saving" @click="draft = null">{{ tx('Отмена') }}</button><button :disabled="busy">{{ saving ? tx('Сохраняем…') : tx('Связать с заказом') }}</button></div>
        </form>
        <div v-else-if="card.can_link" class="actions stock-gap">
          <button v-if="card.payment_draft" type="button" :disabled="busy" @click="emit('create-request', card)">{{ tx('Создать заявку на оплату') }}</button>
          <button type="button" class="secondary" :disabled="busy" @click="draft = {request: ''}">{{ tx('Связать готовую заявку') }}</button>
        </div>
      </div>
    </section>
  </div>
</template>
