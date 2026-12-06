<script setup>
import {computed, ref, watch} from 'vue';
import {tx} from '../i18n/index.js';

const props = defineProps({
  api: {type: Function, required: true},
  currency: {type: String, required: true},
  today: {type: String, default: ''},
});
const selectedMonth = ref('');
const month = computed(() => selectedMonth.value || props.today.slice(0, 7));
const page = ref(1);
const result = ref({items: [], total: 0});
const pending = ref(false);
const failed = ref(false);
const pageSize = 20;
const pages = computed(() => Math.ceil(result.value.total / pageSize));

watch([month, () => props.currency, page], async ([value, currency, number], _, onCleanup) => {
  let current = true;
  onCleanup(() => { current = false; });
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(value)) return;
  const [year, monthNumber] = value.split('-').map(Number);
  const lastDay = new Date(Date.UTC(year, monthNumber, 0)).getUTCDate();
  const query = new URLSearchParams({
    date_from: value + '-01', date_to: value + '-' + lastDay,
    kind: 'in', currency, page: number, page_size: pageSize, paginated: 'true',
  });
  pending.value = true;
  failed.value = false;
  try {
    const response = await props.api('/api/ledger?' + query);
    if (current) result.value = response;
  } catch {
    if (current) failed.value = true;
  } finally {
    if (current) pending.value = false;
  }
}, {immediate: true});
</script>

<template>
  <section class="card" aria-labelledby="monthly-receipts-title">
    <div class="card-h">
      <h2 id="monthly-receipts-title">{{tx('Поступления за месяц')}}</h2>
      <label>{{tx('Месяц')}}
        <input type="month" :value="month" min="1900-01" max="9999-12"
          @change="selectedMonth=$event.target.value;page=1">
      </label>
    </div>
    <div class="card-b">
      <p v-if="pending" role="status">{{tx('Загружаем данные…')}}</p>
      <p v-else-if="failed" role="alert">{{tx('Не удалось загрузить поступления.')}}</p>
      <p v-else-if="!result.items.length">{{tx('За выбранный месяц поступлений в журнале нет.')}}</p>
      <template v-else>
        <div class="table-card">
          <table>
            <thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент')}}</th><th>{{tx('Счёт')}}</th><th class="num">{{tx('Сумма')}}</th></tr></thead>
            <tbody><tr v-for="row in result.items" :key="row.id">
              <td>{{row.date}}</td><td>{{row.counterparty || '—'}}</td><td>{{row.account}}</td>
              <td class="num">{{row.amount}} {{currency}}</td>
            </tr></tbody>
          </table>
        </div>
        <div v-if="pages > 1" class="actions">
          <button type="button" class="secondary" :disabled="page===1" @click="page--">{{tx('Назад')}}</button>
          <span>{{page}} / {{pages}}</span>
          <button type="button" class="secondary" :disabled="page>=pages" @click="page++">{{tx('Далее')}}</button>
        </div>
      </template>
    </div>
  </section>
</template>
