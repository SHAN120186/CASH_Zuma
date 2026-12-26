<script setup>
import {ref, watch, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import Pager from '../stock/Pager.vue';
import {tx, N_} from '../i18n/index.js';
import {formatCents, toCents} from '../overview/format.js';
import {ORDER_STATUS, PAYMENT_STATE, PILL, dateText} from '../stock/labels.js';
import {useServer} from '../stock/useServer.js';

const FILTERS = {open: N_('В работе'), done: N_('Завершённые'), cancelled: N_('Отменённые'), all: N_('Все')};
const props = defineProps({api: Function, refresh: Number, state: {type: Object, required: true}});
const emit = defineEmits(['open']);
const {busy, error, read} = useServer(props);
const data = ref(null), state = props.state;
let timer = null;

async function load(page = state.page) {
  clearTimeout(timer);
  state.page = page;
  const answer = await read('/api/purchases/orders?' + new URLSearchParams({show: state.show, q: state.q.trim(), page}));
  if (answer || error.value) data.value = answer;
  if (answer) state.page = answer.page;
}
function typed() {
  clearTimeout(timer);
  timer = setTimeout(() => load(1), 350);
}
function filter(show) {
  state.show = show;
  load(1);
}
watch(() => props.refresh, () => load(), {immediate: true});
onUnmounted(() => clearTimeout(timer));
</script>
<template>
  <div class="tb">
    <label class="search"><AppIcon name="search"/><input v-model="state.q" type="search" maxlength="120" :aria-label="tx('Поиск заказа')" :placeholder="tx('Номер, поставщик или ИНН')" @input="typed"></label>
    <div class="chips" role="group" :aria-label="tx('Отбор заказов')">
      <button v-for="(label, key) in FILTERS" :key="key" type="button" class="chip" :class="{on: state.show === key}" :aria-pressed="state.show === key" @click="filter(key)">{{ tx(label) }}<template v-if="data"> · {{ data.counts[key] }}</template></button>
    </div>
  </div>
  <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
  <div v-if="busy && !data" class="loading" role="status">{{ tx('Загрузка данных…') }}</div>
  <template v-if="data">
    <div v-if="data.items.length" class="table-card rsp-wrap"><table class="rsp">
      <thead><tr><th>{{ tx('Заказ') }}</th><th>{{ tx('Поставщик') }}</th><th class="num">{{ tx('Сумма') }}</th><th>{{ tx('Поставка') }}</th><th>{{ tx('Оплата') }}</th><th>{{ tx('Состояние') }}</th><th></th></tr></thead>
      <tbody><tr v-for="o in data.items" :key="o.id">
        <td :data-l="tx('Заказ')"><b>№ {{ o.number }}</b><small>{{ dateText(o.order_date) }}</small></td>
        <td :data-l="tx('Поставщик')">{{ o.supplier }}<small v-if="o.supplier_inn">{{ tx('ИНН') }} {{ o.supplier_inn }}</small></td>
        <td class="num" :data-l="tx('Сумма')"><b>{{ formatCents(toCents(o.total), o.currency) }}</b> {{ o.currency }}</td>
        <td :data-l="tx('Поставка')">{{ dateText(o.expected_date) }}<small v-if="o.overdue" class="neg">{{ tx('Срок поставки прошёл') }}</small><small v-if="o.arrived">{{ tx('Принято полностью: {done} из {total}', {done: o.done, total: o.positions}) }}</small></td>
        <td :data-l="tx('Оплата')"><span class="pill" :class="PILL[o.payment.state]">{{ tx(PAYMENT_STATE[o.payment.state]) }}</span></td>
        <td :data-l="tx('Состояние')"><span class="pill" :class="PILL[o.status]">{{ tx(ORDER_STATUS[o.status]) }}</span></td>
        <td data-l=""><button type="button" class="secondary tiny" :aria-label="tx('Открыть заказ № {number}', {number: o.number})" @click="emit('open', o.id)">{{ tx('Открыть') }}</button></td>
      </tr></tbody>
    </table></div>
    <section v-else class="card empty-state"><h2>{{ state.q || data.counts.all ? tx('Ничего не найдено') : tx('Заказов пока нет') }}</h2></section>
    <Pager :data="data" :busy="busy" @open="load"/>
  </template>
</template>
