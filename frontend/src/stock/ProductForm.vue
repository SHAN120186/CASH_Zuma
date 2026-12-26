<script setup>
import {ref} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {TRACKING, UNITS} from './labels.js';
import {useServer} from './useServer.js';

const HINTS = {
  expiry: N_('Для лекарств, субстанций и сырья: в каждом приходе указывают серию и срок.'),
  lot: N_('Для материалов, где важна партия, а срока годности нет.'),
  none: N_('Для упаковки, пряжи и хозяйственных товаров: только общий остаток.'),
};
const props = defineProps({api: Function, product: Object});
const emit = defineEmits(['close', 'saved']);
const {busy, saving, error, send} = useServer(props);
const old = props.product;
const form = ref(old ? {name: old.name, sku: old.sku, manufacturer: old.manufacturer, unit: old.unit, minimum: old.minimum, tracking: old.tracking, note: old.note, archived: old.archived, version: old.version}
  : {name: '', sku: '', manufacturer: '', unit: 'уп', minimum: '0', tracking: 'expiry', note: ''}); // i18n-ignore: код единицы на сервере

async function save() {
  const product = await send(old ? 'PUT' : 'POST', '/api/stock/products' + (old ? '/' + old.id : ''), form.value);
  if (product) emit('saved', product);
}
</script>
<template>
  <section class="card">
    <div class="card-h"><h2>{{ old ? tx('Изменить товар') : tx('Новый товар') }}</h2></div>
    <form class="card-b" @submit.prevent="save">
      <p class="form-note">{{ tx('Одна карточка — это один препарат одной формы, дозировки, фасовки и производителя. Например: «Парацетамол таб. 500 мг № 10».') }}</p>
      <div class="form-grid">
        <label class="wide">{{ tx('Название') }}<input v-model="form.name" required minlength="2" maxlength="200"></label>
        <label>{{ tx('Производитель') }}<input v-model="form.manufacturer" maxlength="160"></label>
        <label>{{ tx('Код товара') }}<input v-model="form.sku" maxlength="40" autocomplete="off"><small>{{ tx('Если оставить пустым, код присвоит система.') }}</small></label>
        <label>{{ tx('Единица измерения') }}<select v-model="form.unit" required><option v-for="unit in UNITS" :key="unit" :value="unit">{{ tx(unit) }}</option></select><small>{{ tx('После первого документа единицу изменить нельзя.') }}</small></label>
        <label>{{ tx('Минимальный остаток') }}<input v-model="form.minimum" inputmode="decimal" maxlength="20"><small>{{ tx('Когда доступный остаток станет меньше, товар попадёт в отбор «Ниже минимума». Ноль — не следить.') }}</small></label>
        <label class="wide">{{ tx('Как учитывать') }}<select v-model="form.tracking" required><option v-for="(label, key) in TRACKING" :key="key" :value="key">{{ tx(label) }}</option></select><small>{{ tx(HINTS[form.tracking]) }}</small></label>
        <label class="wide">{{ tx('Примечание') }}<textarea v-model="form.note" maxlength="400"></textarea></label>
        <label v-if="old" class="wide check-inline"><input v-model="form.archived" type="checkbox"> {{ tx('В архиве: товар не предлагается в документах и заказах') }}</label>
      </div>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="saving" @click="emit('close')">{{ tx('Отмена') }}</button>
        <button :disabled="busy">{{ saving ? tx('Сохраняем…') : tx('Сохранить') }}</button>
      </div>
    </form>
  </section>
</template>
