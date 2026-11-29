<script setup>
// «Найти оплату в выписках» (2.40.0): списания подтверждённых выписок счёта заявки, ещё ждущие проверки.
// Сопоставление идёт через проверенный маршрут строки выписки: сервер повторяет все проверки оплаты,
// второй расход не создаётся. После успеха карточка читается заново.
import {ref} from 'vue';
import {tx} from '../i18n/index.js';

const props = defineProps({
  api: {type: Function, required: true},
  request: {type: Object, required: true},
  money: {type: Function, required: true},
});
const emit = defineEmits(['busy', 'changed']);
const result = ref(null), loading = ref(false), saving = ref(false), error = ref(''), note = ref('');
const dateRu = d => d ? d.split('-').reverse().join('.') : '';
const ready = item => !saving.value && !item.number_conflict && note.value.trim().length >= 10;

async function search() {
  if (loading.value || saving.value) return;
  const id = props.request.id;
  loading.value = true; error.value = ''; result.value = null;
  try {
    const found = await props.api(`/api/requests/${id}/bank-matches`);
    if (found?.request_id === props.request.id) result.value = found;
  } catch (e) {
    error.value = e.message;
  } finally { loading.value = false; }
}

async function match(item) {
  if (!result.value || !ready(item)) return;
  const question = tx('Сопоставить списание № {number} от {date} с заявкой {request}? Заявка будет оплачена датой банка.',
    {number: item.document_number, date: dateRu(item.date), request: props.request.number});
  if (!window.confirm(question)) return;
  saving.value = true; error.value = ''; emit('busy', true);
  try {
    await props.api(`/api/bank-statements/lines/${item.line_id}/match`, {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({request_id: props.request.id, request_version: result.value.request_version,
        payment_date: item.date, confirm: true, note: note.value.trim()})});
    result.value = null; note.value = '';
    emit('changed');
  } catch (e) {
    error.value = e.message;
    if (e.status === 409) { result.value = null; emit('changed'); }
  } finally { saving.value = false; emit('busy', false); }
}
</script>

<template>
  <section class="rq-bank-matches" :aria-label="tx('Оплата в выписках')">
    <button type="button" class="secondary" :disabled="loading || saving" @click="search">{{ loading ? tx('Ищем оплату в выписках…') : tx('Найти оплату в выписках') }}</button>
    <template v-if="result">
      <p v-if="!result.items.length" class="sub" role="status">{{ tx('В подтверждённых выписках этого счёта нет подходящих списаний.') }}</p>
      <template v-else>
        <p class="sub" role="status">{{ tx('Найдено списаний: {n}. Сверьте платёжку и выберите одну.', {n: result.items.length}) }}</p>
        <label class="wide">{{ tx('Комментарий (обязательно, от 10 символов)') }}<textarea v-model="note" minlength="10" maxlength="1000" :disabled="saving"></textarea></label>
        <article v-for="item in result.items" :key="item.line_id" class="form-note">
          <strong>{{ dateRu(item.date) }} · № {{ item.document_number }} · {{ money(item.amount) }} {{ result.currency }}</strong>
          <p>{{ item.correspondent_name }} · {{ tx('ИНН') }} {{ item.correspondent_inn || '—' }}</p>
          <p>{{ item.purpose }}</p>
          <p v-if="item.number_matches" class="sub">{{ tx('В назначении номер этой заявки.') }}</p>
          <p v-if="item.number_conflict" class="warning">{{ tx('В назначении другой номер заявки: {numbers}.', {numbers: item.numbers.join(', ')}) }}</p>
          <p v-if="item.date_differs" class="sub">{{ tx('Дата банка отличается от плановой даты {date}.', {date: dateRu(request.date)}) }}</p>
          <p v-if="item.debit_predates_approval" class="warning">{{ tx('Банк списал раньше утверждения заявки ({date}).', {date: dateRu(result.approved_on)}) }}</p>
          <button type="button" :disabled="!ready(item)" @click="match(item)">{{ tx('Сопоставить') }}</button>
        </article>
      </template>
    </template>
    <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
  </section>
</template>
