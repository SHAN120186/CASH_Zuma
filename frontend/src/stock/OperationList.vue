<script setup>
import {ref, watch, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import Pager from './Pager.vue';
import {tx} from '../i18n/index.js';
import {CAUSES, KINDS, dateText} from './labels.js';
import {useServer} from './useServer.js';

const props = defineProps({api: Function, refresh: Number, state: {type: Object, required: true}});
const emit = defineEmits(['open']);
const {busy, error, read} = useServer(props);
const data = ref(null), state = props.state;
let timer = null;

async function load(page = state.page) {
  clearTimeout(timer);
  state.page = page;
  const answer = await read('/api/stock/operations?' + new URLSearchParams({...(state.kind ? {kind: state.kind} : {}), q: state.q.trim(), page}));
  if (answer || error.value) data.value = answer;
  if (answer) state.page = answer.page;
}
function typed() {
  clearTimeout(timer);
  timer = setTimeout(() => load(1), 350);
}
function filter(kind) {
  state.kind = kind;
  load(1);
}
watch(() => props.refresh, () => load(), {immediate: true});
onUnmounted(() => clearTimeout(timer));
</script>
<template>
  <div class="tb">
    <label class="search"><AppIcon name="search"/><input v-model="state.q" type="search" maxlength="120" :aria-label="tx('Поиск документа')" :placeholder="tx('Номер, поставщик, получатель, накладная или серия')" @input="typed"></label>
    <div class="chips" role="group" :aria-label="tx('Вид документа')">
      <button type="button" class="chip" :class="{on: !state.kind}" :aria-pressed="!state.kind" @click="filter('')">{{ tx('Все') }}</button>
      <button v-for="(label, key) in KINDS" :key="key" type="button" class="chip" :class="{on: state.kind === key}" :aria-pressed="state.kind === key" @click="filter(key)">{{ tx(label) }}</button>
    </div>
  </div>
  <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
  <div v-if="busy && !data" class="loading" role="status">{{ tx('Загрузка данных…') }}</div>
  <template v-if="data">
    <div v-if="data.items.length" class="table-card rsp-wrap"><table class="rsp">
      <thead><tr><th>{{ tx('Документ') }}</th><th>{{ tx('Дата') }}</th><th>{{ tx('Откуда или куда') }}</th><th>{{ tx('Основание') }}</th><th class="num">{{ tx('Строк') }}</th><th>{{ tx('Автор') }}</th><th></th></tr></thead>
      <tbody><tr v-for="d in data.items" :key="d.id">
        <td :data-l="tx('Документ')"><b>{{ tx(KINDS[d.kind]) }} №&nbsp;{{ d.number }}</b><small v-if="d.reversed_by" class="neg">{{ tx('Отменён документом № {number}', {number: d.reversed_by}) }}</small><small v-if="d.reversal_of">{{ tx('Отменяет документ № {number}', {number: d.reversal_of}) }}</small></td>
        <td :data-l="tx('Дата')">{{ dateText(d.date) }}</td>
        <td :data-l="tx('Откуда или куда')">{{ d.cause ? tx(CAUSES[d.cause]) : d.party || '—' }}<small v-if="d.cause && d.party">{{ d.party }}</small></td>
        <td :data-l="tx('Основание')">{{ d.reference || d.note || '—' }}<small v-if="d.order_number">{{ tx('Заказ № {number}', {number: d.order_number}) }}</small></td>
        <td class="num" :data-l="tx('Строк')">{{ d.positions }}</td>
        <td :data-l="tx('Автор')">{{ d.author }}</td>
        <td data-l=""><button type="button" class="secondary tiny" :aria-label="tx('Открыть документ № {number}', {number: d.number})" @click="emit('open', d.id)">{{ tx('Открыть') }}</button></td>
      </tr></tbody>
    </table></div>
    <section v-else class="card empty-state"><h2>{{ state.q || state.kind ? tx('Ничего не найдено') : tx('Складских документов пока нет') }}</h2></section>
    <Pager :data="data" :busy="busy" @open="load"/>
  </template>
</template>
