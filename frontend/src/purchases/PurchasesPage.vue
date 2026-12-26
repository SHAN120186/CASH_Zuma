<script setup>
// Раздел «Закупки»: заказы поставщикам. Приход проводят на складе, а оплату — через раздел «Заявки».
import {ref, reactive, computed, watch, nextTick, onMounted, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import {tx, N_} from '../i18n/index.js';
import OrderList from './OrderList.vue';
import OrderCard from './OrderCard.vue';
import OrderForm from './OrderForm.vue';
import {RETURNED, takeUnfinished} from '../stock/unfinished.js';

const props = defineProps({api: Function, today: String, refresh: Number, canEdit: Boolean, canOpenRequest: Boolean, owner: String});
const emit = defineEmits(['editing', 'open-request', 'create-request']);
const unfinished = takeUnfinished(props.owner);
const view = ref(unfinished ? {...unfinished, order: unfinished.restored.order} : {name: 'list'}), notice = ref(unfinished ? RETURNED : null), typing = ref(false);
const state = reactive({show: 'open', q: '', page: 1});

function open(next, message = null) {
  typing.value = false;
  notice.value = message;
  view.value = next;
  nextTick(() => globalThis.scrollTo?.(0, 0));
}
function saved(answer) {
  if (answer.repeated) open({name: 'list'}, {text: N_('Заказ № {number} уже был сохранён при первой отправке. Откройте его и проверьте.'), number: answer.number});
  else open({name: 'order', id: answer.id}, {text: N_('Черновик заказа № {number} сохранён. Подтвердите его, когда согласуете с поставщиком.'), number: answer.number});
}
const editing = computed(() => view.value.name === 'form' || typing.value);
watch(editing, value => emit('editing', value));
onMounted(() => unfinished && emit('editing', true));
onUnmounted(() => emit('editing', false));
</script>
<template>
  <div v-if="view.name === 'list' && canEdit" class="tb"><button type="button" @click="open({name: 'form'})"><AppIcon name="plus"/> {{ tx('Новый заказ') }}</button></div>
  <p v-if="notice" class="notice" role="status">{{ tx(notice.text, {number: notice.number}) }}</p>
  <OrderList v-if="view.name === 'list'" :api="api" :refresh="refresh" :state="state" @open="id => open({name: 'order', id})"/>
  <OrderCard v-else-if="view.name === 'order'" :key="view.id" :api="api" :id="view.id" :refresh="refresh" :can-open-request="canOpenRequest" @close="open({name: 'list'})" @edit="order => open({name: 'form', order})"
    @open-request="emit('open-request', $event)" @create-request="emit('create-request', $event)" @editing="typing = $event" @acted="notice = null"/>
  <OrderForm v-else :api="api" :today="today" :order="view.order" :owner="owner" :restored="view.restored" @close="open(view.order ? {name: 'order', id: view.order.id} : {name: 'list'})" @saved="saved"/>
</template>
