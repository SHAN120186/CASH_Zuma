<script setup>
// Пересчёт: сотрудник вводит, сколько товара на полке, а сервер проводит разницу.
import {ref, computed} from 'vue';
import DocLine from './DocLine.vue';
import ProductPicker from './ProductPicker.vue';
import {tx} from '../i18n/index.js';
import {nextField} from './fields.js';
import {MIN_REASON, fromThousandths, newToken, qtyText, thousandths} from './labels.js';
import {useChosen} from './useChosen.js';
import {useServer} from './useServer.js';
import {useUnfinished} from './unfinished.js';

const props = defineProps({api: Function, refresh: Number, product: Object, owner: String, restored: Object});
const emit = defineEmits(['close', 'saved']);
const {busy, saving, error, read, send} = useServer(props);
const {chosen, add} = useChosen(props, read);
const token = ref(newToken()), note = ref(''), empty = ref(false);
useUnfinished(props, 'count', {token, note, empty, chosen});
// Серия с введённым количеством видна всегда: скрытая строка молча не попала бы в документ.
const lots = x => [...x.product.lots, ...x.product.empty_lots.filter(lot => empty.value || x.rows[lot.id]?.trim())];
// Разница в тысячных долях; null — серию ещё не посчитали.
function difference(x, lot) {
  const actual = thousandths(x.rows[lot.id]);
  return actual === null ? null : actual - thousandths(lot.quantity);
}
const filled = computed(() => chosen.value.flatMap(x => lots(x).filter(lot => x.rows[lot.id]?.trim()).map(lot => ({lot_id: lot.id, expected: lot.quantity, actual: x.rows[lot.id]}))));
const differs = computed(() => chosen.value.some(x => lots(x).some(lot => difference(x, lot))));
async function save() {
  const answer = await send('POST', '/api/stock/counts', {token: token.value, note: note.value, lines: filled.value});
  if (answer) emit('saved', answer);
}
</script>
<template>
  <section class="card">
    <div class="card-h"><h2>{{ tx('Пересчёт товара') }}</h2></div>
    <form class="card-b" @submit.prevent="save" @keydown.enter="nextField">
      <p class="form-note">{{ tx('Введите, сколько товара лежит на складе на самом деле. Разницу система проведёт сегодняшней датой. Пустые строки не меняются.') }}</p>
      <label class="check-inline"><input v-model="empty" type="checkbox"> {{ tx('Показать серии без остатка') }}</label>
      <div class="doc-lines">
        <DocLine v-for="(x, i) in chosen" :key="x.product.id" :product="x.product" removable @remove="chosen.splice(i, 1)">
          <p v-if="!lots(x).length" class="sub">{{ x.product.empty_lots.length ? tx('Остатка нет. Отметьте «Показать серии без остатка», если товар нашёлся.') : tx('Прихода по товару ещё не было. Начальный остаток проведите приходом без заказа.') }}</p>
          <div v-for="lot in lots(x)" :key="lot.id" class="doc-row">
            <div><b>{{ lot.series ? tx('Серия {series}', {series: lot.series}) : tx('Без серий') }}</b><small>{{ lot.expires ? tx('Срок {expires}', {expires: lot.expires}) + ' · ' : '' }}{{ tx('по учёту {n}', {n: qtyText(lot.quantity)}) }} {{ tx(x.product.unit) }}</small></div>
            <label>{{ tx('На складе фактически') }}, {{ tx(x.product.unit) }}<input v-model="x.rows[lot.id]" inputmode="decimal" maxlength="20" autocomplete="off">
              <small v-if="difference(x, lot) === 0" class="pos">{{ tx('Совпадает с учётом') }}</small>
              <small v-else-if="difference(x, lot)" class="neg">{{ difference(x, lot) > 0 ? tx('Излишек {n}', {n: qtyText(fromThousandths(difference(x, lot)))}) : tx('Недостача {n}', {n: qtyText(fromThousandths(-difference(x, lot)))}) }}</small></label>
          </div>
        </DocLine>
      </div>
      <ProductPicker :api="api" url="/api/stock/options" :disabled="busy" :chosen="chosen.map(x => x.product.id)" @pick="add"/>
      <div class="form-grid stock-gap"><label class="wide">{{ differs ? tx('Причина расхождения (не менее 10 символов)') : tx('Примечание') }}<input v-model="note" maxlength="400" :required="differs" :minlength="differs ? MIN_REASON : undefined"></label></div>
      <p v-if="busy && !saving" class="sub" role="status">{{ tx('Загрузка данных…') }}</p>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="saving" @click="emit('close')">{{ tx('Отмена') }}</button>
        <button :disabled="busy || !filled.length">{{ saving ? tx('Проводим…') : tx('Провести пересчёт') }}</button>
      </div>
    </form>
  </section>
</template>
