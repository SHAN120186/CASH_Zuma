<script setup>
// Раздел «Склад»: товары и складские документы. Цен и сумм здесь нет, их показывает раздел «Закупки».
import {ref, reactive, computed, watch, nextTick, onMounted, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import {tx, N_} from '../i18n/index.js';
import ProductList from './ProductList.vue';
import ProductCard from './ProductCard.vue';
import ProductForm from './ProductForm.vue';
import ReceiptForm from './ReceiptForm.vue';
import IssueForm from './IssueForm.vue';
import CountForm from './CountForm.vue';
import OperationList from './OperationList.vue';
import OperationCard from './OperationCard.vue';
import {RETURNED, takeUnfinished} from './unfinished.js';

const props = defineProps({api: Function, today: String, refresh: Number, canEdit: Boolean, owner: String});
const emit = defineEmits(['editing']);
const DONE = {receipt: N_('Приход № {number} проведён.'), issue: N_('Расход № {number} проведён.'), count: N_('Пересчёт № {number} проведён.'), operation: N_('Документ отменён документом № {number}.')};
const REPEATED = N_('Документ № {number} уже был проведён при первой отправке. Откройте его и проверьте.');
const unfinished = takeUnfinished(props.owner);
const home = {name: 'products'}, view = ref(unfinished || home), notice = ref(unfinished ? RETURNED : null), typing = ref(false);
const products = reactive({show: 'active', days: '90', q: '', page: 1}), operations = reactive({kind: '', q: '', page: 1});
const isForm = computed(() => ['form', 'receipt', 'issue', 'count'].includes(view.value.name));

// Экран помнит, откуда его открыли: «Назад» возвращает в карточку товара или в список.
function open(next, message = null) {
  typing.value = false;
  notice.value = message;
  view.value = next;
  nextTick(() => globalThis.scrollTo?.(0, 0));
}
const show = (name, data = {}) => open({name, from: view.value, ...data});
const back = message => open(view.value.from || home, message);
function saved(answer) {
  const message = {text: answer.repeated ? REPEATED : DONE[view.value.name], number: answer.number};
  if (view.value.from?.name === 'product') return back(message);
  Object.assign(operations, {kind: '', q: '', page: 1});
  open({name: 'operations'}, message);
}
function productSaved(product) {
  if (view.value.product) return back({text: N_('Товар сохранён.')});
  open({name: 'product', id: product.id, from: home}, {text: N_('Товар добавлен. Проведите приход, чтобы появился остаток.')});
}
watch(() => isForm.value || typing.value, value => emit('editing', value));
onMounted(() => unfinished && emit('editing', true));
onUnmounted(() => emit('editing', false));
</script>
<template>
  <div v-if="['products', 'operations'].includes(view.name)" class="tb">
    <div class="seg" role="group" :aria-label="tx('Что показать')">
      <button type="button" :class="{on: view.name === 'products'}" :aria-pressed="view.name === 'products'" @click="open({name: 'products'})">{{ tx('Товары') }}</button>
      <button type="button" :class="{on: view.name === 'operations'}" :aria-pressed="view.name === 'operations'" @click="open({name: 'operations'})">{{ tx('Документы') }}</button>
    </div>
    <div v-if="canEdit" class="grow actions">
      <button type="button" @click="show('receipt')"><AppIcon name="plus"/> {{ tx('Приход товара') }}</button>
      <button type="button" @click="show('issue')">{{ tx('Расход товара') }}</button>
      <button type="button" class="secondary" @click="show('count')">{{ tx('Пересчёт товара') }}</button>
      <button type="button" class="secondary" @click="show('form')">{{ tx('Новый товар') }}</button>
    </div>
  </div>
  <p v-if="notice" class="notice" role="status">{{ tx(notice.text, {number: notice.number}) }}</p>
  <ProductList v-if="view.name === 'products'" :api="api" :refresh="refresh" :state="products" @open="id => show('product', {id})"/>
  <ProductCard v-else-if="view.name === 'product'" :key="view.id" :api="api" :id="view.id" :refresh="refresh" :can-edit="canEdit" @close="back()" @edit="product => show('form', {product})"
    @start="(name, product) => show(name, {product})" @operation="id => show('operation', {id})" @editing="typing = $event"/>
  <ProductForm v-else-if="view.name === 'form'" :api="api" :product="view.product" @close="back()" @saved="productSaved"/>
  <ReceiptForm v-else-if="view.name === 'receipt'" :api="api" :refresh="refresh" :today="today" :product="view.product" :owner="owner" :restored="view.restored" @close="back()" @saved="saved"/>
  <IssueForm v-else-if="view.name === 'issue'" :api="api" :refresh="refresh" :today="today" :product="view.product" :owner="owner" :restored="view.restored" @close="back()" @saved="saved"/>
  <CountForm v-else-if="view.name === 'count'" :api="api" :refresh="refresh" :product="view.product" :owner="owner" :restored="view.restored" @close="back()" @saved="saved"/>
  <OperationList v-else-if="view.name === 'operations'" :api="api" :refresh="refresh" :state="operations" @open="id => show('operation', {id})"/>
  <OperationCard v-else-if="view.name === 'operation'" :key="view.id" :api="api" :id="view.id" :refresh="refresh" :can-edit="canEdit" @close="back()" @saved="saved" @editing="typing = $event"/>
</template>
