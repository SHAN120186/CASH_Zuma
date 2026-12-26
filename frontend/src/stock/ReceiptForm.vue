<script setup>
// Приход: по подтверждённому заказу поставщику или без заказа (начальные остатки, возврат от покупателя).
import {ref, computed, watch} from 'vue';
import DocLine from './DocLine.vue';
import ProductPicker from './ProductPicker.vue';
import {tx, N_} from '../i18n/index.js';
import {nextField} from './fields.js';
import {MIN_REASON, dateText, lastDay, newToken, qtyText} from './labels.js';
import {useServer} from './useServer.js';
import {useUnfinished} from './unfinished.js';

const props = defineProps({api: Function, refresh: Number, today: String, product: Object, owner: String, restored: Object});
const emit = defineEmits(['close', 'saved']);
const {busy, saving, error, read, send} = useServer(props);
// Один ключ на форму: повтор после потерянного ответа не проводит документ второй раз.
const token = ref(newToken());
const form = ref({date: props.today, supplier: '', supplier_inn: '', reference: '', reference_date: '', note: '', quarantine: false, repeat: false});
const orders = ref([]), source = ref(props.product ? 'none' : ''), order = ref(null), lines = ref([]);
const newRow = () => ({quantity: '', series: '', expires: ''});
const addProduct = product => { if (!lines.value.some(x => x.product.id === product.id)) lines.value.push({product, rows: [newRow()]}); };
// Введённое по каждому основанию остаётся, пока форма открыта: случайная смена списка ничего не стирает.
const typed = ref({});
if (props.product) addProduct(props.product);
useUnfinished(props, 'receipt', {token, form, source, order, lines, typed});
let current = source.value;
async function loadOrder() {
  if (order.value) typed.value[source.value] = lines.value;
  const wanted = source.value, answer = await read(`/api/stock/orders/${wanted}`);
  if (!answer || wanted !== source.value) return; // пока шёл ответ, выбрали другое основание
  order.value = answer;
  const rows = new Map((typed.value[wanted] || []).map(x => [x.id, x.rows]));
  lines.value = answer.lines.filter(x => x.left !== '0').map(x => ({...x, product: {...x, id: x.product_id}, rows: rows.get(x.id) || [newRow()]}));
}
async function reload() {
  const answer = await read('/api/stock/orders');
  if (answer) orders.value = answer.items;
  if (source.value && source.value !== 'none') await loadOrder();
}
function choose() {
  // Заказ, который ещё грузится или не загрузился, пустыми строками введённое не заменяет.
  if (current === 'none' || order.value) typed.value[current] = lines.value;
  current = source.value;
  order.value = null;
  lines.value = current === 'none' ? typed.value[current] || [] : [];
  if (source.value && source.value !== 'none') loadOrder();
}
const filled = computed(() => lines.value.flatMap(line => line.rows.filter(row => row.quantity.trim()).map(row => ({
  ...(order.value ? {order_line_id: line.id} : {product_id: line.product.id}), quantity: row.quantity,
  series: line.product.tracking === 'none' ? '' : row.series, expires: line.product.tracking === 'expiry' ? row.expires : ''}))));
// Купленный товар с двумя ценами: по названию строки не различить.
const twice = line => lines.value.filter(x => !x.free && x.product.id === line.product.id).length > 1;
function expiry(row) {
  if (!row.expires.trim()) return null;
  const day = lastDay(row.expires), date = dateText(day);
  if (!day) return {bad: true, text: N_('Введите срок как на упаковке: 05.2027 или 31.05.2027.')};
  return day < props.today ? {bad: true, text: N_('Срок уже истёк: отпускать можно было по {date}.'), date} : {text: N_('Отпускать можно по {date}.'), date};
}
async function save() {
  const {supplier, supplier_inn, ...common} = form.value;
  const body = {...common, token: token.value, reference_date: common.reference_date || null, lines: filled.value};
  const answer = await send('POST', '/api/stock/receipts', order.value ? {...body, order_id: order.value.id, order_version: order.value.version} : {...body, supplier, supplier_inn});
  if (answer) emit('saved', answer);
}
watch(() => props.refresh, reload, {immediate: true});
</script>
<template>
  <section class="card">
    <div class="card-h"><h2>{{ tx('Приход товара') }}</h2></div>
    <form class="card-b" @submit.prevent="save" @keydown.enter="nextField">
      <div class="form-grid">
        <label class="wide">{{ tx('Откуда товар') }}<select v-model="source" required :disabled="saving" @change="choose">
          <option value="" disabled>{{ tx('Выберите заказ поставщику или приход без заказа') }}</option>
          <option v-for="o in orders" :key="o.id" :value="o.id">{{ tx('Заказ № {number}', {number: o.number}) }} · {{ o.supplier }}{{ o.expected_date ? ' · ' + tx('ждём {date}', {date: dateText(o.expected_date)}) : '' }}</option>
          <option value="none">{{ tx('Без заказа: начальные остатки, возврат от покупателя, другой приход') }}</option></select></label>
      </div>
      <template v-if="source === 'none' || order">
        <div class="form-grid stock-gap">
          <template v-if="!order">
            <label>{{ tx('От кого (необязательно)') }}<input v-model="form.supplier" maxlength="160"></label>
            <label>{{ tx('ИНН (необязательно)') }}<input v-model="form.supplier_inn" inputmode="numeric" pattern="[0-9]*" maxlength="20" autocomplete="off"></label>
          </template>
          <label>{{ tx('Номер накладной') }}<input v-model="form.reference" maxlength="60" autocomplete="off" :required="!!order"></label>
          <label>{{ tx('Дата накладной') }}<input v-model="form.reference_date" type="date" :max="form.date" :required="!!order"></label>
          <label>{{ tx('Дата прихода') }}<input v-model="form.date" type="date" :max="today" required></label>
          <label :class="{wide: !order}">{{ order ? tx('Примечание') : tx('Основание прихода (не менее 10 символов)') }}<input v-model="form.note" maxlength="400" :required="!order" :minlength="order ? undefined : MIN_REASON" :placeholder="order ? '' : tx('Начальные остатки')"></label>
          <label class="wide check-inline"><input v-model="form.quarantine" type="checkbox"> {{ tx('Новые серии поставить в карантин до проверки качества') }}</label>
          <label v-if="form.reference" class="wide check-inline"><input v-model="form.repeat" type="checkbox"> {{ tx('Это следующая часть поставки по той же накладной') }}</label>
        </div>
        <p v-if="order?.note" class="form-note stock-gap">{{ tx('Примечание к заказу') }}: {{ order.note }}</p>
        <div class="doc-lines">
          <DocLine v-for="(line, i) in lines" :key="line.product.id + '-' + (line.id || '')" :product="line.product" :removable="!order" @remove="lines.splice(i, 1)">
            <template v-if="order" #side><small>{{ tx('Осталось принять') }}</small><b>{{ qtyText(line.left) }} {{ tx(line.unit) }}</b></template>
            <p v-if="order && (line.free || twice(line))" class="sub">{{ line.free ? tx('Бесплатный товар: принимайте сюда только то, что поставщик дал сверх купленного.') : tx('Строка заказа {n}: этот товар заказан по разным ценам. Количество по строкам уточните в закупках.', {n: line.position}) }}</p>
            <div v-for="(row, n) in line.rows" :key="n" class="doc-row">
              <label>{{ tx('Количество') }}, {{ tx(line.product.unit) }}<input v-model="row.quantity" inputmode="decimal" maxlength="20" autocomplete="off" :required="!order || n > 0 || !!(row.series + row.expires).trim()"></label>
              <label v-if="line.product.tracking !== 'none'">{{ tx('Серия') }}<input v-model="row.series" maxlength="60" autocomplete="off" :required="!!row.quantity.trim()"></label>
              <label v-if="line.product.tracking === 'expiry'">{{ tx('Срок на упаковке') }}<input v-model="row.expires" maxlength="20" autocomplete="off" placeholder="05.2027" :required="!!row.quantity.trim()">
                <small v-if="expiry(row)" :class="{'field-error': expiry(row).bad}">{{ tx(expiry(row).text, {date: expiry(row).date}) }}</small></label>
              <button v-if="n > 0" type="button" class="secondary tiny" @click="line.rows.splice(n, 1)">{{ tx('Убрать серию') }}</button>
            </div>
            <div v-if="line.product.tracking !== 'none'"><button type="button" class="ghost tiny" @click="line.rows.push(newRow())">+ {{ tx('Ещё одна серия') }}</button></div>
          </DocLine>
        </div>
        <ProductPicker v-if="!order" :api="api" url="/api/stock/options" :disabled="saving" :chosen="lines.map(x => x.product.id)" @pick="addProduct"/>
        <p class="sub">{{ order ? tx('Заполните только то, что пришло. Остальное останется в заказе и будет ждать следующего прихода.') : tx('Каждый товар и серию добавьте отдельной строкой.') }}</p>
      </template>
      <p v-if="busy && !saving" class="sub" role="status">{{ tx('Загрузка данных…') }}</p>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="saving" @click="emit('close')">{{ tx('Отмена') }}</button>
        <button :disabled="busy || !filled.length">{{ saving ? tx('Проводим…') : tx('Провести приход') }}</button>
      </div>
    </form>
  </section>
</template>
