<script setup>
// Черновик заказа: поставщик, валюта и строки с ценой. Деньги и остатки от него не меняются.
import {ref, computed, onUnmounted} from 'vue';
import DocLine from '../stock/DocLine.vue';
import MoneyInput from '../MoneyInput.vue';
import ProductPicker from '../stock/ProductPicker.vue';
import {tx} from '../i18n/index.js';
import {formatCents} from '../overview/format.js';
import {nextField} from '../stock/fields.js';
import {lineCents, newToken} from '../stock/labels.js';
import {useServer} from '../stock/useServer.js';
import {useUnfinished} from '../stock/unfinished.js';

const props = defineProps({api: Function, today: String, order: Object, owner: String, restored: Object});
const emit = defineEmits(['close', 'saved']);
const {busy, saving, error, send} = useServer(props), hints = useServer(props);
const old = props.order, token = ref(newToken());
const form = ref({supplier: old?.supplier || '', supplier_inn: old?.supplier_inn || '', currency: old?.currency || 'UZS',
  order_date: old?.order_date || props.today, expected_date: old?.expected_date || '', note: old?.note || ''});
let key = 0;
const line = (product, quantity = '', price = '') => ({key: key++, product, quantity, price});
const lines = ref((old?.lines || []).map(x => line({...x, id: x.product_id}, x.quantity, x.price)));
useUnfinished(props, 'form', {token, form, lines, order: ref(old)});
key = Math.max(key, ...lines.value.map(x => x.key + 1));
const amounts = computed(() => lines.value.map(x => lineCents(x.quantity, x.price)));
const total = computed(() => amounts.value.reduce((sum, n) => sum === null || n === null ? null : sum + n, 0));

// Подсказка поставщика: прежние заказы и справочник контрагентов.
const suppliers = ref([]);
let timer = null, picked = old ? {name: old.supplier, inn: old.supplier_inn} : null;
function typed() {
  clearTimeout(timer);
  // ИНН выбранного или прежнего поставщика не остаётся при другом названии.
  if (picked && form.value.supplier !== picked.name && form.value.supplier_inn === picked.inn) form.value.supplier_inn = '';
  picked = null;
  suppliers.value = [];
  if (form.value.supplier.trim().length > 1) timer = setTimeout(findSuppliers, 300);
}
async function findSuppliers() {
  const answer = await hints.read(`/api/purchases/suppliers?q=${encodeURIComponent(form.value.supplier.trim())}`);
  if (answer && !picked) suppliers.value = answer.items;
}
function choose(item) {
  picked = item;
  suppliers.value = [];
  Object.assign(form.value, {supplier: item.name, supplier_inn: item.inn});
}
async function save() {
  const body = {...form.value, expected_date: form.value.expected_date || null, lines: lines.value.map(x => ({product_id: x.product.id, quantity: x.quantity, price: String(x.price)}))};
  const answer = old ? await send('PUT', `/api/purchases/orders/${old.id}`, {...body, version: old.version}) : await send('POST', '/api/purchases/orders', {...body, token: token.value});
  if (answer) emit('saved', answer);
}
onUnmounted(() => clearTimeout(timer));
</script>
<template>
  <section class="card">
    <div class="card-h"><h2>{{ old ? tx('Изменить заказ № {number}', {number: old.number}) : tx('Новый заказ поставщику') }}</h2></div>
    <form class="card-b" @submit.prevent="save" @keydown.enter="nextField">
      <div class="form-grid">
        <label class="wide">{{ tx('Поставщик') }}<input v-model="form.supplier" required minlength="2" maxlength="160" autocomplete="off" @input="typed">
          <span v-if="suppliers.length" class="actions" role="group" :aria-label="tx('Найденные поставщики')"><button v-for="item in suppliers" :key="item.name + item.inn" type="button" class="secondary tiny" @click="choose(item)">{{ [item.name, item.inn].filter(Boolean).join(' · ') }}</button></span></label>
        <label>{{ tx('ИНН (необязательно)') }}<input v-model="form.supplier_inn" inputmode="numeric" pattern="[0-9]*" maxlength="20" autocomplete="off"></label>
        <label>{{ tx('Валюта') }}<select v-model="form.currency" required><option v-for="c in ['UZS', 'USD', 'EUR']" :key="c" :value="c">{{ c }}</option></select></label>
        <label>{{ tx('Дата заказа') }}<input v-model="form.order_date" type="date" :max="today" required></label>
        <label>{{ tx('Когда ждём поставку (необязательно)') }}<input v-model="form.expected_date" type="date" :min="form.order_date"></label>
        <label class="wide">{{ tx('Примечание (его увидит склад)') }}<textarea v-model="form.note" maxlength="1000"></textarea></label>
      </div>
      <div class="doc-lines">
        <DocLine v-for="(x, i) in lines" :key="x.key" :product="x.product" removable @remove="lines.splice(i, 1)">
          <template #side><small>{{ tx('Сумма') }}</small><b>{{ formatCents(amounts[i], form.currency) }}</b></template>
          <div class="doc-row">
            <label>{{ tx('Количество') }}, {{ tx(x.product.unit) }}<input v-model="x.quantity" inputmode="decimal" maxlength="20" autocomplete="off" required></label>
            <label>{{ tx('Цена с НДС за единицу') }}, {{ form.currency }}<MoneyInput v-model="x.price" maxlength="24" required/></label>
          </div>
        </DocLine>
      </div>
      <ProductPicker :api="api" url="/api/purchases/products" :disabled="saving" @pick="item => lines.push(line(item))"/>
      <p class="sub">{{ tx('Бесплатный товар добавьте отдельной строкой с ценой 0.') }}</p>
      <p class="sumline" aria-live="polite">{{ tx('Итого') }}: <b>{{ lines.length && total !== null ? formatCents(total, form.currency) + ' ' + form.currency : '—' }}</b></p>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="saving" @click="emit('close')">{{ tx('Отмена') }}</button>
        <button :disabled="busy || !lines.length">{{ saving ? tx('Сохраняем…') : tx('Сохранить черновик') }}</button>
      </div>
    </form>
  </section>
</template>
