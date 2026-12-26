<script setup>
import {ref, watch, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import Pager from './Pager.vue';
import {tx, N_} from '../i18n/index.js';
import {dateText, qtyText} from './labels.js';
import {useServer} from './useServer.js';

const FILTERS = {active: N_('Все'), low: N_('Ниже минимума'), soon: N_('Истекает срок'), expired: N_('Просрочено'), held: N_('Карантин и блокировка'), archived: N_('Архив')};
// Отбор хранится у страницы: после карточки товара список открывается таким же.
const props = defineProps({api: Function, refresh: Number, state: {type: Object, required: true}});
const emit = defineEmits(['open']);
const {busy, error, read} = useServer(props);
const data = ref(null), state = props.state;
let timer = null;

async function load(page = state.page) {
  clearTimeout(timer);
  state.page = page;
  const answer = await read('/api/stock/products?' + new URLSearchParams({show: state.show, days: state.days, q: state.q.trim(), page}));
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
    <label class="search"><AppIcon name="search"/><input v-model="state.q" type="search" maxlength="120" :aria-label="tx('Поиск товара')" :placeholder="tx('Название, код, производитель или серия')" @input="typed"></label>
    <label v-if="['soon', 'active'].includes(state.show)" class="fld">{{ tx('Срок истекает за') }}
      <select v-model="state.days" @change="load(1)"><option v-for="n in [30, 90, 180]" :key="n" :value="n">{{ tx('{n} дн.', {n}) }}</option></select></label>
  </div>
  <div class="chips stock-filters" role="group" :aria-label="tx('Отбор товаров')">
    <button v-for="(label, key) in FILTERS" :key="key" type="button" class="chip" :class="{on: state.show === key}" :aria-pressed="state.show === key" @click="filter(key)">{{ tx(label) }}<template v-if="data"> · {{ data.counts[key] }}</template></button>
  </div>
  <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
  <div v-if="busy && !data" class="loading" role="status">{{ tx('Загрузка данных…') }}</div>
  <template v-if="data">
    <div v-if="data.items.length" class="table-card rsp-wrap"><table class="rsp">
      <thead><tr><th>{{ tx('Товар') }}</th><th class="num">{{ tx('Остаток') }}</th><th class="num">{{ tx('Доступно') }}</th><th class="num">{{ tx('Ждём по заказам') }}</th><th>{{ tx('Ближайший срок') }}</th><th>{{ tx('Внимание') }}</th><th></th></tr></thead>
      <tbody><tr v-for="p in data.items" :key="p.id">
        <td class="stock-name" :data-l="tx('Товар')"><b>{{ p.name }}</b><small>{{ [p.sku, p.manufacturer].filter(Boolean).join(' · ') }}</small></td>
        <td class="num" :data-l="tx('Остаток')">{{ qtyText(p.quantity) }} {{ tx(p.unit) }}</td>
        <td class="num" :data-l="tx('Доступно')"><b>{{ qtyText(p.usable) }}</b> {{ tx(p.unit) }}</td>
        <td class="num" :class="{'stock-none': p.awaited === '0'}" :data-l="tx('Ждём по заказам')">{{ p.awaited === '0' ? '—' : qtyText(p.awaited) + ' ' + tx(p.unit) }}</td>
        <td :class="{'stock-none': !p.nearest}" :data-l="tx('Ближайший срок')">{{ dateText(p.nearest) }}</td>
        <td :class="{'stock-none': !(p.is_low || p.is_expired || p.is_soon || p.is_held)}" :data-l="tx('Внимание')"><span class="stock-marks">
          <span v-if="p.is_low" class="pill warn">{{ tx('Ниже минимума') }}</span>
          <span v-if="p.is_expired" class="pill bad">{{ tx('Просрочено') }}: {{ qtyText(p.expired) }}</span>
          <span v-if="p.is_soon" class="pill warn">{{ tx('Истекает срок') }}: {{ qtyText(p.soon) }}</span>
          <span v-if="p.is_held" class="pill plan">{{ tx('Карантин и блокировка') }}: {{ qtyText(p.held) }}</span></span></td>
        <td data-l=""><button type="button" class="secondary tiny" :aria-label="tx('Открыть товар {name}', {name: p.name})" @click="emit('open', p.id)">{{ tx('Открыть') }}</button></td>
      </tr></tbody>
    </table></div>
    <section v-else class="card empty-state">
      <h2>{{ state.q || state.show !== 'active' ? tx('Ничего не найдено') : tx('Товаров пока нет') }}</h2>
      <p v-if="!state.q && state.show === 'active'">{{ tx('Добавьте товар, затем проведите приход без заказа с начальными остатками.') }}</p>
    </section>
    <Pager :data="data" :busy="busy" @open="load"/>
  </template>
</template>
