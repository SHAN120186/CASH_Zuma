<script setup>
// Поиск товара в складских документах и заказах: по названию, коду или производителю.
import {ref, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import {tx} from '../i18n/index.js';
import {expectLine} from './fields.js';
import {qtyText} from './labels.js';
import {useServer} from './useServer.js';

const props = defineProps({api: Function, url: String, disabled: Boolean, chosen: {type: Array, default: () => []}});
const emit = defineEmits(['pick']);
const {busy, error, read} = useServer(props);
const q = ref(''), found = ref(null);
let timer = null, turn = 0;

async function search() {
  clearTimeout(timer);
  const mine = ++turn, data = await read(`${props.url}?q=${encodeURIComponent(q.value.trim())}`);
  if (data && mine === turn) found.value = data;
}
function typed() {
  clearTimeout(timer);
  timer = setTimeout(search, 300);
}
// Поздний ответ поиска не открывает список снова, когда товар уже выбран.
function pick(item) {
  clearTimeout(timer);
  turn++;
  q.value = '';
  found.value = null;
  expectLine();
  emit('pick', item);
}
onUnmounted(() => clearTimeout(timer));
</script>
<template>
  <div class="picker">
    <label class="search"><AppIcon name="search"/><input v-model="q" type="search" maxlength="120" autocomplete="off" :disabled="disabled" :aria-label="tx('Добавить товар в документ')"
      :placeholder="tx('Добавить товар: название, код или производитель')" @focus="found || search()" @input="typed" @keydown.enter.prevent="search"></label>
    <p v-if="error" class="field-error" role="alert">{{ tx(error) }}</p>
    <p v-else-if="busy && !found" class="sub" role="status">{{ tx('Ищем товар…') }}</p>
    <p v-else-if="found && !found.items.length" class="sub" role="status">{{ tx('Товар не найден. Новый товар добавляют в разделе «Склад».') }}</p>
    <div v-else-if="found" class="picker-list" role="group" :aria-label="tx('Найденные товары')">
      <button v-for="item in found.items" :key="item.id" type="button" class="ghost" :disabled="disabled || chosen.includes(item.id)" @click="pick(item)">
        <span><b>{{ item.name }}</b><small>{{ [item.sku, item.manufacturer].filter(Boolean).join(' · ') }}</small></span>
        <span class="nowrap">{{ qtyText(item.quantity) }} {{ tx(item.unit) }}</span>
      </button>
      <p v-if="found.total > found.items.length" class="sub">{{ tx('Показаны первые {n} из {total}. Уточните поиск.', {n: found.items.length, total: found.total}) }}</p>
    </div>
  </div>
</template>
