<script setup>
// Проведённый документ. Его не правят: ошибку исправляют отменой, и обе записи остаются в истории.
import {ref, watch, onUnmounted} from 'vue';
import {tx} from '../i18n/index.js';
import {vFirstField} from './fields.js';
import {CAUSES, KINDS, MIN_REASON, dateText, newToken, qtyText, timeText} from './labels.js';
import {useServer} from './useServer.js';

const props = defineProps({api: Function, id: Number, refresh: Number, canEdit: Boolean});
const emit = defineEmits(['close', 'saved', 'editing']);
const {busy, saving, error, read, send} = useServer(props);
const card = ref(null), draft = ref(null);

async function load() {
  const answer = await read(`/api/stock/operations/${props.id}`);
  if (answer) card.value = answer;
}
async function reverse() {
  const answer = await send('POST', `/api/stock/operations/${props.id}/reverse`, draft.value);
  if (answer) emit('saved', answer);
}
watch(() => props.refresh, load, {immediate: true});
watch(draft, value => {
  error.value = ''; // прежний отказ относился к другой форме
  emit('editing', !!value);
});
onUnmounted(() => emit('editing', false));
</script>
<template>
  <div class="tb"><button type="button" class="ghost" @click="emit('close')">← {{ tx('Назад') }}</button></div>
  <p v-if="error" class="error stock-said" role="alert">{{ tx(error) }}</p>
  <div v-if="busy && !card" class="loading" role="status">{{ tx('Загрузка данных…') }}</div>
  <section v-if="card" class="card">
    <div class="card-h"><h2>{{ tx(KINDS[card.kind]) }} №&nbsp;{{ card.number }}</h2>
      <span v-if="card.reversed_by" class="pill bad">{{ tx('Отменён документом № {number}', {number: card.reversed_by}) }}</span></div>
    <div class="card-b">
      <div class="kv">
        <div><small>{{ tx('Дата') }}</small><b>{{ dateText(card.date) }}</b></div>
        <div v-if="card.reversal_of"><small>{{ tx('Что отменено') }}</small><b>{{ tx('Документ № {number}', {number: card.reversal_of}) }}</b></div>
        <div v-if="card.cause"><small>{{ tx('Причина расхода') }}</small><b>{{ tx(CAUSES[card.cause]) }}</b></div>
        <div v-if="card.party"><small>{{ card.cause ? tx('Кому отпущен товар') : tx('От кого') }}</small><b>{{ card.party }}</b></div>
        <div v-if="card.order_number"><small>{{ tx('Основание') }}</small><b>{{ tx('Заказ № {number}', {number: card.order_number}) }}</b></div>
        <div v-if="card.reference"><small>{{ tx('Накладная') }}</small><b>{{ card.reference }}{{ card.reference_date ? ' · ' + dateText(card.reference_date) : '' }}</b></div>
        <div v-if="card.note"><small>{{ card.kind === 'reversal' ? tx('Причина отмены') : tx('Примечание') }}</small><b>{{ card.note }}</b></div>
        <div><small>{{ tx('Кто провёл и когда') }}</small><b>{{ card.author }} · {{ timeText(card.created_at) }}</b></div>
      </div>
      <div class="rsp-wrap table-scroll"><table class="rsp">
        <thead><tr><th>{{ tx('Товар') }}</th><th>{{ tx('Серия') }}</th><th>{{ tx('Срок на упаковке') }}</th><th class="num">{{ tx('Количество') }}</th></tr></thead>
        <tbody><tr v-for="x in card.lines" :key="x.id">
          <td :data-l="tx('Товар')"><b>{{ x.name }}</b><small>{{ x.sku }}</small></td>
          <td :data-l="tx('Серия')">{{ x.series || '—' }}</td>
          <td :data-l="tx('Срок на упаковке')">{{ x.expires || '—' }}</td>
          <td class="num" :data-l="tx('Количество')"><b>{{ qtyText(x.quantity) }}</b> {{ tx(x.unit) }}<small v-if="x.counted !== null">{{ tx('По факту: {n}', {n: qtyText(x.counted)}) }}</small></td>
        </tr></tbody>
      </table></div>
      <template v-if="canEdit && card.can_reverse">
        <div v-if="!draft" class="form-actions"><button type="button" class="secondary" @click="draft = {token: newToken(), reason: ''}">{{ tx('Отменить документ') }}</button></div>
        <form v-else v-first-field class="doc-line" @submit.prevent="reverse">
          <h3>{{ tx('Отменить документ № {number}', {number: card.number}) }}</h3>
          <p class="sub">{{ tx('Система проведёт обратное движение сегодняшней датой. Оба документа останутся в истории.') }}</p>
          <label>{{ tx('Причина (не менее 10 символов)') }}<textarea v-model="draft.reason" required :minlength="MIN_REASON" maxlength="400"></textarea></label>
          <div class="form-actions"><button type="button" class="secondary" :disabled="saving" @click="draft = null">{{ tx('Не отменять') }}</button><button class="danger-btn" :disabled="busy">{{ saving ? tx('Проводим…') : tx('Отменить документ') }}</button></div>
        </form>
      </template>
    </div>
  </section>
</template>
