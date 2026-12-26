<script setup>
// Расход: отгрузка, передача в производство, возврат поставщику и списание по сериям.
import {ref, computed, watch} from 'vue';
import DocLine from './DocLine.vue';
import ProductPicker from './ProductPicker.vue';
import {tx, N_} from '../i18n/index.js';
import {nextField} from './fields.js';
import {CAUSES, LOT_STATUS, MIN_REASON, fromThousandths, newToken, qtyText, thousandths} from './labels.js';
import {useChosen} from './useChosen.js';
import {useServer} from './useServer.js';
import {useUnfinished} from './unfinished.js';

const props = defineProps({api: Function, refresh: Number, today: String, product: Object, owner: String, restored: Object});
const emit = defineEmits(['close', 'saved']);
const {busy, saving, error, read, send} = useServer(props);
const {chosen, add} = useChosen(props, read);
const token = ref(newToken());
const form = ref({date: props.today, cause: '', recipient: '', reference: '', note: ''});
useUnfinished(props, 'issue', {token, form, chosen});
const needsRecipient = computed(() => ['shipment', 'return'].includes(form.value.cause));

// Те же запреты, что на сервере: отпускают только разрешённую и не просроченную на дату документа серию.
function refusal(lot) {
  if (['shipment', 'production'].includes(form.value.cause)) {
    if (lot.status !== 'released') return LOT_STATUS[lot.status];
    if (lot.until && lot.until < (form.value.date || props.today)) return CAUSES.expired;
    if (lot.age === 'missing') return N_('Не указан срок годности');
  }
  return '';
}
const open = x => x.product.lots.filter(lot => !refusal(lot));
const filled = computed(() => chosen.value.flatMap(x => open(x).filter(lot => x.rows[lot.id]?.trim()).map(lot => ({lot_id: lot.id, quantity: x.rows[lot.id]}))));
// Общее количество раскладывается по сериям: сначала с ближайшим сроком годности.
function spread(x) {
  let left = thousandths(x.total) ?? 0;
  x.rows = {};
  x.auto = true;
  for (const lot of open(x)) {
    const n = Math.min(left, thousandths(lot.quantity));
    if (n > 0) x.rows[lot.id] = fromThousandths(n);
    left -= n;
  }
}
const typed = x => open(x).map(lot => x.rows[lot.id]?.trim()).filter(Boolean).map(thousandths);
const sum = rows => rows.length && !rows.includes(null) ? fromThousandths(rows.reduce((a, b) => a + b, 0)) : '';
// Правка по серии меняет и общее количество: на экране всегда одно число.
function byHand(x) {
  x.auto = false;
  x.total = sum(typed(x));
}
// Другая причина, дата или новый остаток меняют доступные серии. Заново раскладывается только то, что разложила форма.
watch(() => [form.value.cause, form.value.date, ...chosen.value.map(x => x.product)], () => {
  // Поле общего количества не исчезает, когда после обновления осталась одна серия: в нём введённое число.
  for (const x of chosen.value) x.whole ||= x.product.lots.length > 1;
  chosen.value.filter(x => x.auto).forEach(spread);
});
const short = x => (thousandths(x.total) ?? 0) > open(x).reduce((all, lot) => all + thousandths(lot.quantity), 0);
// Товар без количества или количество, которое легло на серии не целиком, молча не пропускается.
const unfinished = x => !typed(x).length || !!x.total.trim() && thousandths(x.total) !== thousandths(sum(typed(x)));
async function save() {
  if (chosen.value.some(unfinished)) {
    error.value = N_('Проверьте количество: по каждому товару оно должно быть указано и полностью разложено по сериям. Лишний товар уберите из документа.');
    return;
  }
  const answer = await send('POST', '/api/stock/issues', {...form.value, token: token.value, lines: filled.value});
  if (answer) emit('saved', answer);
}
</script>
<template>
  <section class="card">
    <div class="card-h"><h2>{{ tx('Расход товара') }}</h2></div>
    <form class="card-b" @submit.prevent="save" @keydown.enter="nextField">
      <div class="form-grid">
        <label>{{ tx('Причина расхода') }}<select v-model="form.cause" required><option value="" disabled>{{ tx('Выберите причину') }}</option><option v-for="(label, key) in CAUSES" :key="key" :value="key">{{ tx(label) }}</option></select></label>
        <label>{{ needsRecipient ? tx('Кому отпущен товар') : tx('Кому отпущен товар (необязательно)') }}<input v-model="form.recipient" maxlength="160" :required="needsRecipient" :minlength="needsRecipient ? 2 : undefined"></label>
        <label>{{ tx('Дата расхода') }}<input v-model="form.date" type="date" :max="today" required></label>
        <label>{{ tx('Номер документа (необязательно)') }}<input v-model="form.reference" maxlength="60" autocomplete="off"></label>
        <label class="wide">{{ form.cause === 'other' ? tx('Причина (не менее 10 символов)') : tx('Примечание') }}<input v-model="form.note" maxlength="400" :required="form.cause === 'other'" :minlength="form.cause === 'other' ? MIN_REASON : undefined">
          <small>{{ tx('Если отпускаете не ближайшую по сроку серию, напишите здесь почему.') }}</small></label>
      </div>
      <div class="doc-lines">
        <DocLine v-for="(x, i) in chosen" :key="x.product.id" :product="x.product" removable @remove="chosen.splice(i, 1)">
          <template #side><small>{{ tx('Доступно') }}</small><b>{{ qtyText(x.product.usable) }} {{ tx(x.product.unit) }}</b></template>
          <p v-if="!x.product.lots.length" class="sub">{{ tx('Товара на складе нет.') }}</p>
          <div v-else-if="x.whole" class="doc-row"><label>{{ tx('Сколько всего') }}, {{ tx(x.product.unit) }}<input v-model="x.total" inputmode="decimal" maxlength="20" autocomplete="off" @input="spread(x)">
            <small v-if="short(x)" class="field-error">{{ tx('На складе меньше: распределено всё, что можно взять.') }}</small><small v-else>{{ tx('Разложим по сериям, начиная с ближайшего срока.') }}</small></label></div>
          <div v-for="lot in x.product.lots" :key="lot.id" class="doc-row" :class="{'doc-row-off': refusal(lot)}">
            <div><b>{{ lot.series ? tx('Серия {series}', {series: lot.series}) : tx('Без серий') }}</b><small>{{ lot.expires ? tx('Срок {expires}', {expires: lot.expires}) + ' · ' : '' }}{{ tx('остаток {n}', {n: qtyText(lot.quantity)}) }} {{ tx(x.product.unit) }}</small></div>
            <p v-if="refusal(lot)" class="sub">{{ tx('Отпускать нельзя') }}: {{ tx(refusal(lot)) }}</p>
            <label v-else>{{ tx('Количество') }}, {{ tx(x.product.unit) }}<input v-model="x.rows[lot.id]" inputmode="decimal" maxlength="20" autocomplete="off" @input="byHand(x)"></label>
          </div>
        </DocLine>
      </div>
      <ProductPicker :api="api" url="/api/stock/options" :disabled="busy" :chosen="chosen.map(x => x.product.id)" @pick="add"/>
      <p v-if="busy && !saving" class="sub" role="status">{{ tx('Загрузка данных…') }}</p>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="saving" @click="emit('close')">{{ tx('Отмена') }}</button>
        <button :disabled="busy || !filled.length">{{ saving ? tx('Проводим…') : tx('Провести расход') }}</button>
      </div>
    </form>
  </section>
</template>
