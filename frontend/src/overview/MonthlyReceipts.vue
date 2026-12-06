<script setup>
import {computed, ref, watch} from 'vue';
import {formatAmount, formatCents, toCents} from './format.js';
import {tx} from '../i18n/index.js';

const props = defineProps({
  api: {type: Function, required: true},
  currency: {type: String, required: true},
  month: {type: String, required: true},
  historical: Boolean,
  history: {type: Object, default: null},
});
const page = ref(1);
const result = ref({items: [], total: 0});
const pending = ref(false);
const failed = ref(false);
const pageSize = 20;
const amount = (value, currency) => formatCents(toCents(value), currency);
const indicators = computed(() => {
  const totals = props.history?.month_totals;
  return totals ? [
    [tx('Остаток на начало месяца'), totals.opening],
    [tx('Поступления'), totals.income],
    [tx('Расходы'), totals.expense],
    [tx('Остаток на конец месяца'), totals.closing],
  ] : [];
});
const pages = computed(() => Math.ceil(result.value.total / pageSize));

watch([() => props.month, () => props.currency, () => props.historical, page], async ([value, currency, historical, number], _, onCleanup) => {
  let current = true;
  onCleanup(() => { current = false; });
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(value)) return;
  const [year, monthNumber] = value.split('-').map(Number);
  const lastDay = new Date(Date.UTC(year, monthNumber, 0)).getUTCDate();
  const query = new URLSearchParams({
    date_from: value + '-01', date_to: value + '-' + lastDay,
    kind: historical ? 'flow' : 'in', currency, page: number, page_size: pageSize, paginated: 'true', effective_only: 'true',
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
      <h2 id="monthly-receipts-title">{{historical ? tx('Движение денег за месяц') : tx('Поступления за месяц')}}</h2>
    </div>
    <div class="card-b">
      <div v-if="indicators.length" class="sumrow">
        <div v-for="[label, value] in indicators" :key="label" class="card tile">
          <div class="k">{{label}}</div>
          <div class="v num" :title="amount(value, currency)">{{formatAmount(toCents(value), currency)}} <small>{{currency}}</small></div>
          <div v-if="formatAmount(toCents(value), currency) !== amount(value, currency)" class="d num">{{amount(value, currency)}} {{currency}}</div>
        </div>
      </div>
      <p v-if="pending" role="status">{{tx('Загружаем данные…')}}</p>
      <p v-else-if="failed" role="alert">{{tx('Не удалось загрузить поступления.')}}</p>
      <p v-else-if="!result.items.length">{{tx('За выбранный месяц в журнале нет операций.')}}</p>
      <template v-else>
        <div class="table-card">
          <table>
            <thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент')}}</th><th>{{tx('Банк или касса')}}</th><th v-if="historical" class="num">{{tx('На начало дня')}}</th><th class="num">{{tx('Поступления')}}</th><th v-if="historical" class="num">{{tx('Расходы')}}</th><th v-if="historical" class="num">{{tx('На конец дня')}}</th></tr></thead>
            <tbody><tr v-for="row in result.items" :key="row.id">
              <td>{{row.date}}</td><td>{{row.counterparty || '—'}}</td><td>{{row.account}}</td>
              <td v-if="historical" class="num">{{history?.opening_by_day?.[row.date] == null ? '—' : amount(history.opening_by_day[row.date], currency)}}</td>
              <td v-for="kind in (historical ? ['in', 'out'] : ['in'])" :key="kind" class="num">
                <template v-if="row.kind===kind">
                  <strong>{{formatAmount(toCents(row.amount), currency)}} {{currency}}</strong>
                  <small v-if="formatAmount(toCents(row.amount), currency)!==amount(row.amount, currency)" style="display:block">
                    {{amount(row.amount, currency)}} {{currency}}
                  </small>
                </template>
                <span v-else>—</span>
              </td>
              <td v-if="historical" class="num">{{history?.closing_by_day?.[row.date] == null ? '—' : amount(history.closing_by_day[row.date], currency)}}</td>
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
