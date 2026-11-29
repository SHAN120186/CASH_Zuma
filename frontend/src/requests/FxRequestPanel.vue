<script setup>
// Валютная заявка: сколько валюты нужно, сколько уже куплено конвертацией, и кнопка «Конвертация».
// Оплата поставщику — обычный «Факт оплаты» заявки.
import {ref} from 'vue';
import {tx} from '../i18n/index.js';
import {positive, dateRu, shown} from './treasury.js';
import ConversionForm from '../conversion/ConversionForm.vue';

const props = defineProps({api: {type: Function, required: true}, request: {type: Object, required: true}, fx: {type: Object, required: true},
  money: {type: Function, required: true}, accounts: {type: Array, default: () => []}, categories: {type: Array, default: () => []}});
const emit = defineEmits(['busy', 'changed']);
const open = ref(false), notice = ref('');
function done(result) {
  open.value = false;
  notice.value = 'Конвертация проведена: валюта пришла на счёт заявки. Теперь заявку можно оплатить кнопкой «Факт оплаты».';
  emit('changed', result?.treasury || null);
}
</script>

<template>
  <section class="treasury-panel" :aria-label="tx('Конвертация под заявку')">
    <div class="panel-head"><h3>{{ tx('Конвертация под заявку') }}</h3>
      <span class="pill" :class="positive(fx.missing) ? 'warn' : 'good'">{{ positive(fx.missing) ? tx('Не хватает {value} {currency}', {value: money(fx.missing), currency: fx.currency}) : tx('Валюта куплена') }}</span></div>
    <div class="treasury-tiles">
      <div class="tile"><div class="k">{{ tx('Нужно по заявке') }}</div><div class="v num">{{ money(fx.amount) }} <small>{{ fx.currency }}</small></div></div>
      <div class="tile"><div class="k">{{ tx('Куплено конвертацией') }}</div><div class="v num">{{ money(fx.bought) }} <small>{{ fx.currency }}</small></div></div>
    </div>
    <ul v-if="fx.conversions.length" class="fx-list">
      <li v-for="c in fx.conversions" :key="c.id"><span>{{ dateRu(c.date) }}<template v-if="c.uzs_amount"> · {{ shown(c.uzs_amount, 'UZS') }} UZS → </template><template v-else> · </template><b class="num">{{ shown(c.currency_amount, c.currency) }} {{ c.currency }}</b></span>
        <small v-if="c.rate" class="sub">{{ tx('курс {rate}', {rate: shown(c.rate, 'UZS')}) }}<template v-if="c.fee_amount && positive(c.fee_amount)"> · {{ tx('комиссия {fee} UZS', {fee: shown(c.fee_amount, 'UZS')}) }}</template> · {{ c.from_account }}</small></li>
    </ul>
    <p v-if="notice" class="notice" role="status">{{ tx(notice) }}</p>
    <div v-if="fx.can_convert && !open" class="actions">
      <button type="button" :class="{secondary: !positive(fx.missing)}" @click="open = true; notice = ''">{{ tx('Конвертация') }}</button>
    </div>
    <div v-if="open" class="treasury-action">
      <h4>{{ tx('Конвертация сумов в {currency}', {currency: fx.currency}) }}</h4>
      <ConversionForm :api="api" :accounts="accounts" :categories="categories" :money="money"
        :request="{id: fx.request_id, number: fx.number, account_id: fx.account_id, account: fx.account, currency: fx.currency}"
        @close="open = false" @done="done" @busy="emit('busy', $event)" />
    </div>
  </section>
</template>

<style scoped>
.treasury-panel{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--surface-muted);margin:16px 0;min-width:0}
.panel-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}.panel-head h3{margin:0}
.treasury-tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}
.treasury-tiles .tile{background:var(--surface);border:1px solid var(--line);border-radius:12px}.treasury-tiles .v{font-size:20px}
.fx-list{list-style:none;margin:0 0 10px;padding:0;display:grid;gap:6px}
.fx-list li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 12px;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:var(--surface);font-size:13px}
.treasury-action{margin-top:14px;padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--surface);min-width:0}.treasury-action h4{margin:0 0 12px}
.treasury-panel button{max-width:100%;white-space:normal}
@media(max-width:520px){.treasury-panel{padding:12px}}
</style>
