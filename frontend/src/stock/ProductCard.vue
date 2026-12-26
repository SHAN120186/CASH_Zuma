<script setup>
// Карточка товара: остаток, серии со сроками и состоянием, история движений.
import {ref, computed, watch, onUnmounted} from 'vue';
import AppIcon from '../AppIcon.vue';
import Pager from './Pager.vue';
import {tx, N_} from '../i18n/index.js';
import {vFirstField} from './fields.js';
import {CAUSES, KINDS, LOT_STATUS, MIN_REASON, TRACKING, dateText, qtyText} from './labels.js';
import {useServer} from './useServer.js';

const STATUS_PILL = {released: 'good', quarantine: 'plan', blocked: 'bad'};
const props = defineProps({api: Function, id: Number, refresh: Number, canEdit: Boolean});
const emit = defineEmits(['close', 'edit', 'start', 'operation', 'editing']);
const {busy, saving, error, read, send} = useServer(props);
const card = ref(null), series = ref(''), draft = ref(null), done = ref(''), empty = ref(false);
const lots = computed(() => card.value ? [...card.value.lots, ...card.value.empty_lots] : []);
// Срок и состояние серии без остатка тоже исправляют: иначе её не принять повторно после отмены прихода.
const rows = computed(() => empty.value ? lots.value : card.value.lots);
const signed = value => (/^(-|0$)/.test(value) ? '' : '+') + qtyText(value);

async function load(page = 1) {
  const answer = await read(`/api/stock/products/${props.id}?` + new URLSearchParams({page, ...(series.value ? {lot_id: series.value} : {})}));
  if (answer) card.value = answer;
}
const change = lot => { done.value = ''; draft.value = {kind: 'status', lot, status: lot.status === 'released' ? 'quarantine' : 'released', reason: ''}; };
const correct = lot => { done.value = ''; draft.value = {kind: 'series', lot, series: lot.series, expires: lot.expires, reason: ''}; };
async function save() {
  const {kind, lot, status, reason, expires} = draft.value;
  const answer = kind === 'status' ? await send('POST', `/api/stock/lots/${lot.id}/status`, {version: lot.version, status, reason})
    : await send('PUT', `/api/stock/lots/${lot.id}`, {version: lot.version, series: draft.value.series, expires: card.value.tracking === 'expiry' ? expires : '', reason});
  if (!answer) return;
  draft.value = null;
  await load();
  done.value = kind === 'status' ? N_('Состояние серии изменено.') : N_('Серия исправлена.');
}
watch(() => props.refresh, () => load(card.value?.history.page), {immediate: true});
watch(draft, value => {
  error.value = ''; // прежний отказ относился к другой форме
  emit('editing', !!value);
});
onUnmounted(() => emit('editing', false));
</script>
<template>
  <div class="tb"><button type="button" class="ghost" @click="emit('close')">← {{ tx('Назад') }}</button></div>
  <p v-if="error" class="error stock-said" role="alert">{{ tx(error) }}</p>
  <p v-if="done" class="notice stock-said" role="status">{{ tx(done) }}</p>
  <div v-if="busy && !card" class="loading" role="status">{{ tx('Загрузка данных…') }}</div>
  <div v-if="card" class="stock-cards">
    <section class="card">
      <div class="card-h"><div><h2>{{ card.name }}</h2><small>{{ [card.sku, card.manufacturer].filter(Boolean).join(' · ') }}</small></div>
        <span v-if="card.archived" class="pill gray">{{ tx('Архив') }}</span><span v-else-if="card.is_low" class="pill warn">{{ tx('Ниже минимума') }}</span></div>
      <div class="card-b">
        <div class="kv">
          <div><small>{{ tx('Доступно') }}</small><b>{{ qtyText(card.usable) }} {{ tx(card.unit) }}</b></div>
          <div><small>{{ tx('Всего на складе') }}</small><b>{{ qtyText(card.quantity) }} {{ tx(card.unit) }}</b></div>
          <div v-if="card.is_expired"><small>{{ tx('Просрочено') }}</small><b class="neg">{{ qtyText(card.expired) }} {{ tx(card.unit) }}</b></div>
          <div v-if="card.is_held"><small>{{ tx('Карантин и блокировка') }}</small><b>{{ qtyText(card.held) }} {{ tx(card.unit) }}</b></div>
          <div v-if="card.awaited !== '0'"><small>{{ tx('Ждём по заказам') }}</small><b>{{ qtyText(card.awaited) }} {{ tx(card.unit) }}</b></div>
          <div><small>{{ tx('Минимальный остаток') }}</small><b>{{ card.minimum === '0' ? tx('Не задан') : qtyText(card.minimum) + ' ' + tx(card.unit) }}</b></div>
          <div><small>{{ tx('Как учитывать') }}</small><b>{{ tx(TRACKING[card.tracking]) }}</b></div>
          <div v-if="card.note"><small>{{ tx('Примечание') }}</small><b>{{ card.note }}</b></div>
        </div>
        <div v-if="canEdit" class="actions">
          <template v-if="!card.archived">
            <button type="button" class="tiny" @click="emit('start', 'receipt', card)">{{ tx('Приход товара') }}</button>
            <button type="button" class="tiny" :disabled="!card.lots.length" @click="emit('start', 'issue', card)">{{ tx('Расход товара') }}</button>
            <button type="button" class="secondary tiny" :disabled="!lots.length" @click="emit('start', 'count', card)">{{ tx('Пересчёт товара') }}</button>
          </template>
          <button type="button" class="secondary tiny" @click="emit('edit', card)"><AppIcon name="edit"/> {{ tx('Изменить') }}</button>
        </div>
      </div>
    </section>

    <section v-if="card.tracking !== 'none'" class="card">
      <div class="card-h"><h2>{{ tx('Серии на складе') }}</h2>
        <label v-if="card.empty_lots.length" class="check-inline"><input v-model="empty" type="checkbox" :disabled="!!draft"> {{ tx('Показать серии без остатка') }}</label></div>
      <div class="card-b">
        <p v-if="!card.lots.length" class="sub">{{ tx('Серий с остатком нет.') }}</p>
        <div v-if="rows.length" class="rsp-wrap table-scroll"><table class="rsp">
          <thead><tr><th>{{ tx('Серия') }}</th><th v-if="card.tracking === 'expiry'">{{ tx('Срок на упаковке') }}</th><th v-if="card.tracking === 'expiry'">{{ tx('Отпускать по') }}</th><th class="num">{{ tx('Остаток') }}</th><th>{{ tx('Состояние') }}</th><th></th></tr></thead>
          <tbody><template v-for="lot in rows" :key="lot.id">
            <tr>
              <td :data-l="tx('Серия')"><b>{{ lot.series }}</b></td>
              <td v-if="card.tracking === 'expiry'" :data-l="tx('Срок на упаковке')">{{ lot.expires || '—' }}</td>
              <td v-if="card.tracking === 'expiry'" :data-l="tx('Отпускать по')">{{ dateText(lot.until) }}
                <small v-if="lot.age === 'expired'" class="neg">{{ tx('Просрочено') }}</small><small v-else-if="lot.age === 'missing'" class="neg">{{ tx('Не указан срок годности') }}</small><small v-else-if="lot.age === 'soon'" class="stock-soon">{{ tx('Осталось дней: {n}', {n: lot.days_left}) }}</small></td>
              <td class="num" :data-l="tx('Остаток')">{{ qtyText(lot.quantity) }} {{ tx(card.unit) }}</td>
              <td :data-l="tx('Состояние')"><span class="pill" :class="STATUS_PILL[lot.status]">{{ tx(LOT_STATUS[lot.status]) }}</span><small v-if="lot.status_note">{{ lot.status_note }}</small></td>
              <td data-l=""><div v-if="canEdit" class="actions"><button type="button" class="secondary tiny" :disabled="busy" @click="change(lot)">{{ tx('Изменить состояние') }}</button><button type="button" class="secondary tiny" :disabled="busy" @click="correct(lot)">{{ tx('Исправить серию') }}</button></div></td>
            </tr>
            <tr v-if="draft?.lot.id === lot.id" class="detail-row"><td :colspan="card.tracking === 'expiry' ? 6 : 4" class="detail-cell">
              <form :key="draft.kind" v-first-field class="doc-line" @submit.prevent="save">
                <h3>{{ draft.kind === 'status' ? tx('Состояние серии {series}', {series: lot.series}) : tx('Исправить серию {series}', {series: lot.series}) }}</h3>
                <p class="sub">{{ draft.kind === 'status' ? tx('Серию в карантине и заблокированную серию нельзя отгрузить и передать в производство. Возврат поставщику и списание остаются доступны.') : tx('Исправляют только опечатку: остаток и документы серии не меняются.') }}</p>
                <div class="form-grid">
                  <label v-if="draft.kind === 'status'">{{ tx('Новое состояние') }}<select v-model="draft.status" required><option v-for="key in Object.keys(LOT_STATUS).filter(x => x !== draft.lot.status)" :key="key" :value="key">{{ tx(LOT_STATUS[key]) }}</option></select></label>
                  <template v-else>
                    <label>{{ tx('Серия') }}<input v-model="draft.series" required maxlength="60" autocomplete="off"></label>
                    <label v-if="card.tracking === 'expiry'">{{ tx('Срок на упаковке') }}<input v-model="draft.expires" required maxlength="20" placeholder="05.2027" autocomplete="off"></label>
                  </template>
                  <label class="wide">{{ tx('Причина (не менее 10 символов)') }}<textarea v-model="draft.reason" required :minlength="MIN_REASON" maxlength="400"></textarea></label>
                </div>
                <div class="form-actions"><button type="button" class="secondary" :disabled="saving" @click="draft = null">{{ tx('Отмена') }}</button><button :disabled="busy">{{ saving ? tx('Сохраняем…') : tx('Сохранить') }}</button></div>
              </form>
            </td></tr>
          </template></tbody>
        </table></div>
      </div>
    </section>

    <section class="card">
      <div class="card-h"><h2>{{ tx('Движение товара') }}</h2>
        <label v-if="card.tracking !== 'none' && lots.length > 1" class="fld">{{ tx('Серия') }} <select v-model="series" @change="load(1)"><option value="">{{ tx('Все серии') }}</option><option v-for="lot in lots" :key="lot.id" :value="lot.id">{{ lot.series }}</option></select></label></div>
      <div class="card-b">
        <p v-if="!card.history.items.length" class="sub">{{ tx('Документов по товару ещё нет.') }}</p>
        <div v-else class="rsp-wrap table-scroll"><table class="rsp">
          <thead><tr><th>{{ tx('Дата') }}</th><th>{{ tx('Документ') }}</th><th v-if="card.tracking !== 'none'">{{ tx('Серия') }}</th><th class="num">{{ tx('Количество') }}</th><th>{{ tx('Откуда или куда') }}</th><th></th></tr></thead>
          <tbody><tr v-for="m in card.history.items" :key="m.movement_id">
            <td :data-l="tx('Дата')">{{ dateText(m.date) }}</td>
            <td :data-l="tx('Документ')">{{ tx(KINDS[m.kind]) }} №&nbsp;{{ m.number }}<small v-if="m.reversed_by" class="neg">{{ tx('Отменён документом № {number}', {number: m.reversed_by}) }}</small></td>
            <td v-if="card.tracking !== 'none'" :data-l="tx('Серия')">{{ m.series || '—' }}</td>
            <td class="num" :data-l="tx('Количество')"><b>{{ signed(m.quantity) }}</b><small v-if="m.counted !== null">{{ tx('По факту: {n}', {n: qtyText(m.counted)}) }}</small></td>
            <td :data-l="tx('Откуда или куда')">{{ m.cause ? tx(CAUSES[m.cause]) : '' }}<small v-if="m.party">{{ m.party }}</small><small v-if="!m.cause && !m.party">{{ m.note || '—' }}</small></td>
            <td data-l=""><button type="button" class="secondary tiny" @click="emit('operation', m.id)">{{ tx('Открыть') }}</button></td>
          </tr></tbody>
        </table></div>
        <Pager :data="card.history" :busy="busy" @open="load"/>
      </div>
    </section>
  </div>
</template>
