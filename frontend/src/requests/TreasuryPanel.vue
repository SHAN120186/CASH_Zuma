<script setup>
// Карточка заявки: панель оплаты корпоративной картой, конвертации под валютную заявку или (2.39.0)
// перевода сумовой заявки в валюту на проверке бухгалтера.
// Действия доступны по полям can_* ответа сервера.
import {ref, watch, onUnmounted} from 'vue';
import {tx} from '../i18n/index.js';
import CardPaymentPanel from './CardPaymentPanel.vue';
import FxRequestPanel from './FxRequestPanel.vue';
import CurrencyPlanPanel from './CurrencyPlanPanel.vue';

const props = defineProps({api: {type: Function, required: true}, request: {type: Object, required: true}, money: {type: Function, required: true},
  accounts: {type: Array, default: () => []}, categories: {type: Array, default: () => []}});
const emit = defineEmits(['busy', 'changed', 'open-request', 'loaded']);
const data = ref(null), error = ref(''), loading = ref(false);
let alive = true, generation = 0;

async function load() {
  const current = ++generation, id = props.request.id;
  loading.value = true; error.value = '';
  try {
    const result = await props.api(`/api/treasury/requests/${id}`);
    if (alive && current === generation && props.request.id === id) data.value = result;
  } catch (e) { if (alive && current === generation) error.value = e.message; }
  finally { if (alive && current === generation) loading.value = false; }
}
watch(() => [props.request.id, props.request.version, props.request.status], load, {immediate: true});
watch(data, value => emit('loaded', value));
onUnmounted(() => { alive = false; generation++; });

function changed(result) {
  // Данные заменяет только ответ в форме этой карточки; иначе (конфликт версий, ответ без данных) — перечитать.
  if (result?.request_id === props.request.id && result.kind) data.value = result;
  else load();
  emit('changed', result);
}
</script>

<template>
  <p v-if="loading && !data" class="sub" role="status">{{ tx('Загружаем…') }}</p>
  <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
  <CardPaymentPanel v-if="data?.kind === 'card' && data.card" :api="api" :request="request" :card="data.card" :money="money"
    @busy="emit('busy', $event)" @changed="changed" />
  <FxRequestPanel v-if="data?.kind === 'fx' && data.fx" :api="api" :request="request" :fx="data.fx" :money="money"
    :accounts="accounts" :categories="categories" @busy="emit('busy', $event)" @changed="changed" />
  <CurrencyPlanPanel v-if="data?.kind === 'uzs' && data.uzs?.can_plan" :api="api" :request="request" :uzs="data.uzs"
    @busy="emit('busy', $event)" @changed="changed" />
</template>
