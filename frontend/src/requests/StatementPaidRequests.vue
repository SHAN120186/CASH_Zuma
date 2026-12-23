<script setup>
// 2.41.0 «Закрыть оплаченные по выпискам»: все подтверждённые выписки компании за один раз.
// Однозначные пары отмечены заранее и закрываются одним подтверждением; спорные выбирает человек;
// заявки, чьё списание учтено выпиской другого банка, ждут «Перенести операции на другой банк».
// Сервер подписывает предпросмотр: если что-то изменилось, закрытие не проводится.
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from '../i18n/index.js';
import {toCents, formatCents, formatShortDate} from '../overview/format.js';

const props = defineProps({
  api: {type: Function, required: true},
  companyId: {type: Number, required: true},
  canView: {type: Boolean, default: false},
  compact: {type: Boolean, default: false},
  // Право «Перенести операции на другой банк»: без него кнопки «Открыть перенос операций» нет.
  canMove: {type: Boolean, default: false},
});
const emit = defineEmits(['changed', 'open-operations-move']);
const preview = ref(null), links = ref([]), pays = ref([]), picks = ref({}), reason = ref(''), confirmed = ref(false);
const busy = ref(false), uncertain = ref(false), error = ref(''), notice = ref(''), failed = ref([]);
const matchPicks = ref({}), matchNotes = ref({});
const documentChecks = ref({});
const unlinkRow = ref(null), unlinkReason = ref(''), unlinkConfirmed = ref(false);
let generation = 0;
// The server takes at most this many rows in one confirmation; the rest closes on the next check.
const LIMITS = {link: 500, pay: 200, pairs: 100};

// Списание учтено выпиской старого банка до даты переноса: перенос операций его не закроет.
const BEFORE_CUTOFF = N_('Списание учтено выпиской старого банка до даты переноса — перенос операций его не закроет. Финансовый директор возвращает заявку на старый банк и сопоставляет её там.');
const KIND = {link: N_('привязка без новой операции'), pay: N_('оплата по строке выписки (первый расход)')};
const BASIS = {cf_number: N_('номер заявки в назначении'), amount_inn: N_('сумма и ИНН получателя'),
  amount_inn_date: N_('сумма, ИНН и плановая дата')};

function resetPreview() {
  documentChecks.value = {};
  preview.value = null; links.value = []; pays.value = []; picks.value = {}; reason.value = ''; confirmed.value = false;
  matchPicks.value = {}; matchNotes.value = {}; unlinkRow.value = null; unlinkReason.value = ''; unlinkConfirmed.value = false;
}
function invalidate() {
  generation++; resetPreview(); busy.value = false; uncertain.value = false; error.value = ''; notice.value = ''; failed.value = [];
}
watch(() => [props.companyId, props.canView], invalidate);
onUnmounted(invalidate);

const money = (value, currency) => `${formatCents(toCents(value), currency)} ${currency}`;
const ready = computed(() => preview.value?.ready || []);
const manualLinks = computed(() => (preview.value?.manual || []).filter(row => row.kind === 'link'));
const needsDocuments = row => row.candidates.some(item => item.request_id === picks.value[row.line_id] && (item.paid_before_approval || item.order_unknown));
const orderUnknown = row => row.candidates.some(item => item.request_id === picks.value[row.line_id] && item.order_unknown && !item.paid_before_approval);
const manualMatches = computed(() => (preview.value?.manual || []).filter(row => row.kind === 'match'));
const canLink = computed(() => preview.value?.can_link === true);
const canUnlink = computed(() => preview.value?.can_unlink === true);
const pairs = computed(() => Object.entries(picks.value).filter(([, request]) => Number.isInteger(request))
  .map(([line, request]) => ({line_id: Number(line), request_id: request, ...(documentChecks.value[line] === true ? {documents_checked: true} : {})})));
const stuckMove = computed(() => (preview.value?.stuck || []).filter(item => item.action !== 'before_cutoff'));
const stuckBeforeCutoff = computed(() => (preview.value?.stuck || []).filter(item => item.action === 'before_cutoff'));
const oneClick = computed(() => links.value.length + pays.value.length);
const canSubmit = computed(() => !busy.value && !uncertain.value && canLink.value && typeof preview.value?.token === 'string'
  && oneClick.value + pairs.value.length > 0 && reason.value.trim().length >= 10 && confirmed.value
    && manualLinks.value.every(row => !needsDocuments(row) || documentChecks.value[row.line_id] === true)
  && links.value.length <= LIMITS.link && pays.value.length <= LIMITS.pay && pairs.value.length <= LIMITS.pairs
  && new Set(pairs.value.map(pair => pair.request_id)).size === pairs.value.length
  && links.value.every(id => ready.value.some(row => row.kind === 'link' && row.line_id === id))
  && pays.value.every(id => ready.value.some(row => row.kind === 'pay' && row.line_id === id)));
const closeLabel = computed(() => pairs.value.length
  ? tx('Закрыть однозначные: {count}, выбранные вручную: {manual}', {count: oneClick.value, manual: pairs.value.length})
  : tx('Закрыть однозначные: {count}', {count: oneClick.value}));

const bulkDocumentRows = computed(() => manualLinks.value.filter(row => needsDocuments(row)));
const allDocumentsChecked = computed(() => bulkDocumentRows.value.length > 0 && bulkDocumentRows.value.every(row => documentChecks.value[row.line_id] === true));
function setAllDocumentChecks(on) {
  if (busy.value || uncertain.value || !canLink.value) return;
  const next = {...documentChecks.value};
  for (const row of bulkDocumentRows.value) next[row.line_id] = on === true;
  documentChecks.value = next;
  confirmed.value = false;
}
function chosen(row) {
  return (row.kind === 'pay' ? pays : links).value.includes(row.line_id);
}
function toggle(row, on) {
  if (busy.value || uncertain.value || !ready.value.includes(row)) return;
  const list = row.kind === 'pay' ? pays : links;
  if (on && list.value.length >= LIMITS[row.kind] && !list.value.includes(row.line_id)) return;
  list.value = on ? [...new Set([...list.value, row.line_id])] : list.value.filter(id => id !== row.line_id);
  confirmed.value = false;
}
function pick(row, requestId) {
  if (busy.value || uncertain.value || !manualLinks.value.includes(row)) return;
  if (requestId !== null && !row.candidates.some(item => item.request_id === requestId)) return;
  if (requestId !== null && !Number.isInteger(picks.value[row.line_id]) && pairs.value.length >= LIMITS.pairs) return;
  // Одна заявка — одна строка: выбор этой же заявки в другой спорной строке снимается.
  const kept = Object.fromEntries(Object.entries(picks.value).filter(([line, request]) => requestId === null
    || request !== requestId || Number(line) === row.line_id));
  picks.value = {...kept, [row.line_id]: requestId};
  documentChecks.value = {};
  confirmed.value = false;
}
function lost(e) {
  return !Number.isInteger(e?.status) || e.status >= 500;
}

async function check(keepMessages = false) {
  if (!props.canView || (busy.value && !keepMessages)) return;
  const current = ++generation; busy.value = true; resetPreview(); error.value = '';
  if (!keepMessages) { notice.value = ''; failed.value = []; }
  try {
    const result = await props.api('/api/bank-statements/request-links/company/preview',
      {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
    if (current !== generation || !props.canView) return;
    if (!Array.isArray(result?.ready) || !Array.isArray(result.manual) || !Array.isArray(result.stuck)
        || typeof result.token !== 'string') throw Error(tx('Не удалось проверить выписки.'));
    preview.value = result; uncertain.value = false;
    // Однозначные пары отмечены заранее: их можно снять перед подтверждением.
    links.value = result.ready.filter(row => row.kind === 'link').map(row => row.line_id).slice(0, LIMITS.link);
    pays.value = result.ready.filter(row => row.kind === 'pay').map(row => row.line_id).slice(0, LIMITS.pay);
  } catch (e) { if (current === generation) error.value = e.message || tx('Не удалось проверить выписки.'); }
  finally { if (current === generation) busy.value = false; }
}

async function close() {
  if (!canSubmit.value) return;
  const current = ++generation; busy.value = true; error.value = ''; notice.value = ''; failed.value = [];
  const body = {token: preview.value.token, line_ids: [...links.value], pay_line_ids: [...pays.value],
    pairs: pairs.value, reason: reason.value.trim(), confirm: true};
  try {
    const result = await props.api('/api/bank-statements/request-links/company/commit',
      {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (current !== generation || !props.canView) return;
    if (!Number.isInteger(result?.linked) || !Number.isInteger(result.paid) || !Array.isArray(result.failed))
      throw Error(tx('Не удалось подтвердить закрытие.'));
    const linked = result.linked + (result.manual_linked || 0);
    notice.value = [linked ? tx('Привязано заявок: {count}. Остатки не изменились.', {count: linked}) : '',
      result.paid ? tx('Оплачено по строкам выписки: {count}.', {count: result.paid}) : '',
      !linked && !result.paid ? tx('Ни одна строка не закрыта. Причины ниже.') : ''].filter(Boolean).join(' ');
    failed.value = result.failed;
    if (linked || result.paid) emit('changed');
    // Оплата одной выписки может сделать сверенной следующую: проверяем заново.
    busy.value = false; await check(true);
  } catch (e) {
    if (current !== generation) return;
    // 409: выписки или заявки изменились — нужна новая проверка. Другой отказ (403, 422) оставляет проверку,
    // выбор и причину: исправьте выбор и подтвердите снова.
    if (lost(e) || e.status === 409) resetPreview(); else confirmed.value = false;
    if (lost(e)) { uncertain.value = true; error.value = tx('Ответ о закрытии не получен. Проверьте выписки заново перед повтором.'); }
    else error.value = e.message || tx('Не удалось подтвердить закрытие.');
  } finally { if (current === generation) busy.value = false; }
}

async function match(row) {
  const requestId = matchPicks.value[row.line_id], note = (matchNotes.value[row.line_id] || '').trim();
  const candidate = row.candidates.find(item => item.request_id === requestId);
  if (busy.value || uncertain.value || !canLink.value || !candidate || note.length < 10) return;
  const current = ++generation; busy.value = true; error.value = ''; notice.value = ''; failed.value = [];
  try {
    const result = await props.api(`/api/bank-statements/lines/${row.line_id}/match`, {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({request_id: candidate.request_id, request_version: candidate.request_version, confirm: true, note})});
    if (current !== generation || !props.canView) return;
    if (result?.request_id !== candidate.request_id) throw Error(tx('Не удалось подтвердить сопоставление.'));
    notice.value = tx('Строка сопоставлена с заявкой {number}.', {number: candidate.number});
    emit('changed'); busy.value = false; await check(true);
  } catch (e) {
    if (current !== generation) return;
    resetPreview();
    if (lost(e)) { uncertain.value = true; error.value = tx('Ответ о сопоставлении не получен. Проверьте выписки заново перед повтором.'); }
    else error.value = e.message || tx('Не удалось подтвердить сопоставление.');
  } finally { if (current === generation) busy.value = false; }
}

function choose(row, requestId) {
  if (busy.value || uncertain.value || !row.candidates.some(item => item.request_id === requestId)) return;
  matchPicks.value = {...matchPicks.value, [row.line_id]: requestId};
}
function write(row, value) {
  matchNotes.value = {...matchNotes.value, [row.line_id]: value};
}

function startUnlink(row) {
  if (!canUnlink.value || busy.value || uncertain.value) return;
  unlinkRow.value = row; unlinkReason.value = ''; unlinkConfirmed.value = false;
}
async function unlink() {
  const row = unlinkRow.value;
  if (!row || !canUnlink.value || busy.value || uncertain.value || !unlinkConfirmed.value || unlinkReason.value.trim().length < 10) return;
  const current = ++generation; busy.value = true; error.value = ''; notice.value = ''; failed.value = [];
  try {
    const result = await props.api(`/api/bank-statements/lines/${row.line_id}/request-link/unlink`, {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({request_id: row.request_id, request_version: row.request_version, reason: unlinkReason.value.trim(), confirm: true})});
    if (current !== generation || !props.canView) return;
    if (result?.line_id !== row.line_id || result.status !== 'approved') throw Error(tx('Не удалось подтвердить отвязку.'));
    notice.value = tx('Списание отвязано. Заявка {number} снова утверждена.', {number: row.number});
    emit('changed'); busy.value = false; await check(true);
  } catch (e) {
    if (current !== generation) return;
    resetPreview();
    if (lost(e)) { uncertain.value = true; error.value = tx('Ответ об отвязке не получен. Проверьте выписки заново перед повтором.'); }
    else error.value = e.message || tx('Не удалось подтвердить отвязку.');
  } finally { if (current === generation) busy.value = false; }
}

function stuckHint(item) {
  if (item.action === 'before_cutoff') return tx(item.hint || item.text || BEFORE_CUTOFF);
  if (item.action === 'move_operations') return tx('Списание учтено выпиской старого банка «{from}». Перенесите операции на «{to}», затем проверьте заново.',
    {from: item.line_account_name, to: item.request_account_name});
  if (item.action === 'change_bank') return tx('Заявка на старом банке «{from}», а списание — в выписке «{to}». Смените банк оплаты заявки, затем проверьте заново.',
    {from: item.request_account_name, to: item.line_account_name});
  return tx('Списание в выписке «{line}», а заявка на «{request}». Проверьте, каким банком оплачена заявка.',
    {line: item.line_account_name, request: item.request_account_name});
}
function openMove(item) {
  emit('open-operations-move', {from_account_id: item.line_account_id, to_account_id: item.request_account_id});
}
</script>

<template>
 <section v-if="canView" class="paid-requests" :class="compact?'inline-search':'card'" :aria-label="tx('Закрыть оплаченные по выпискам')">
  <div class="paid-heading">
   <h3 v-if="!compact">{{tx('Закрыть оплаченные по выпискам')}}</h3>
   <button type="button" class="secondary" :disabled="busy" @click="check()">{{busy && !preview ? tx('Проверяем…') : tx(uncertain ? N_('Проверить выписки заново') : N_('Найти оплаченные заявки'))}}</button>
  </div>
  <p v-if="error" class="error" role="alert">{{tx(error)}}</p><p v-if="notice" role="status">{{notice}}</p>
  <ul v-if="failed.length" class="failed"><li v-for="item in failed" :key="item.line_id">{{tx('Не закрыта {number}:', {number: item.number})}} {{tx(item.reason)}}</li></ul>
  <template v-if="preview">
   <p v-if="!canLink" class="sub">{{tx('Закрывает заявки расчётный бухгалтер. Здесь видно, какие заявки ждут переноса операций и что уже привязано.')}}</p>
   <p v-else-if="!ready.length && !preview.manual.length" class="sub" role="status">{{stuckMove.length
     ? tx('Закрыть сейчас нечего: сначала перенесите операции старого банка («Перенести операции на другой банк»), затем проверьте заново.')
     : stuckBeforeCutoff.length ? tx('Закрыть сейчас нечего. Что сделать с заявками ниже, написано у каждой.')
     : tx('Оплаченных заявок для закрытия не найдено.')}}</p>

    <p v-if="canLink && (ready.length || manualLinks.length)" class="sub">{{tx('Выбрано однозначных: {count}', {count: oneClick})}} · {{tx('Требуют выбора: {count}', {count: manualLinks.length - pairs.length})}}</p>
   <template v-if="ready.length && canLink">
    <h4>{{tx('Однозначные: {count}', {count: ready.length})}}</h4>
    <div class="table-scroll"><table><thead><tr><th></th><th>{{tx('Дата')}}</th><th>{{tx('Счёт')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Сумма')}}</th><th>{{tx('Заявка')}}</th><th>{{tx('Как закроется')}}</th></tr></thead><tbody>
     <tr v-for="row in ready" :key="`${row.kind}-${row.line_id}`">
      <td><input type="checkbox" :aria-label="tx('Выбрать строку')" :checked="chosen(row)" :disabled="busy || uncertain" @change="toggle(row, $event.target.checked)"></td>
      <td>{{formatShortDate(row.date)}}</td>
      <td>{{row.account_name}}</td>
      <td>{{row.counterparty}}<small>{{row.counterparty_inn || '—'}} · {{row.document_number}}</small></td>
      <td>{{money(row.amount, row.currency)}}</td>
      <td>{{row.number}} · {{row.request_counterparty}}<small>{{tx('Статья')}}: {{row.category_name}}</small></td>
      <td>{{tx(KIND[row.kind])}}<small>{{tx('Совпали: {basis}', {basis: tx(BASIS[row.basis] || '')})}}</small><small v-if="row.kind === 'link'">{{tx('Остатки не изменятся.')}}</small></td>
     </tr>
    </tbody></table></div>
   </template>

   <template v-if="manualLinks.length && canLink">
    <h4>{{tx('Спорные: выберите заявку вручную')}}</h4>
    <div v-for="row in manualLinks" :key="`manual-${row.line_id}`" class="manual-row">
     <p><b>{{formatShortDate(row.date)}} · {{row.account_name}} · {{money(row.amount, row.currency)}}</b> — {{row.counterparty}} ({{row.counterparty_inn || '—'}}) · {{row.document_number}}<small>{{row.purpose}}</small></p>
     <p class="sub">{{row.reasons.map(text => tx(text)).join(' ')}}</p>
     <fieldset :disabled="busy || uncertain"><legend>{{tx('Какая заявка оплачена этим списанием')}}</legend>
      <select :aria-label="tx('Заявка для спорной строки')" :value="picks[row.line_id] ?? ''" @change="pick(row, $event.target.value === '' ? null : Number($event.target.value))">
        <option value="">{{tx('Не выбирать сейчас')}}</option>
        <option v-for="item in row.candidates" :key="item.request_id" :value="item.request_id">{{item.number}} · {{item.counterparty}} · {{money(item.amount, row.currency)}} · {{tx('до {date}', {date: formatShortDate(item.due_date)})}}</option>
      </select>

     </fieldset>
     <label v-if="needsDocuments(row)" class="check"><input v-model="documentChecks[row.line_id]" type="checkbox" :disabled="busy || uncertain">{{orderUnknown(row) ? tx('Порядок оплаты и утверждения неизвестен: даты совпадают. Я сверил номер, дату и назначение банковского документа с документами заявки; подтверждаю привязку без новой проводки') : tx('Оплата до утверждения заявки. Я сверил номер, дату и назначение банковского документа с документами заявки; подтверждаю привязку без новой проводки')}}</label>
    </div>
    <label v-if="bulkDocumentRows.length" class="check">
      <input type="checkbox" :checked="allDocumentsChecked" :disabled="busy || uncertain" @change="setAllDocumentChecks($event.target.checked)">
      {{tx('Я сверил номер, дату и назначение банковских документов с документами всех выбранных заявок, требующих сверки; подтверждаю привязку без новой проводки')}}
    </label>
   </template>

   <div v-if="canLink && (ready.length || manualLinks.length)" class="review-actions">
    <label>{{tx('Причина закрытия (не менее 10 символов)')}}<input v-model="reason" maxlength="1000" :disabled="busy || uncertain"></label>
    <label class="check"><input v-model="confirmed" type="checkbox" :disabled="busy || uncertain || !(oneClick + pairs.length)"> {{tx('Проверил: эти списания оплатили выбранные заявки. Второго расхода не будет.')}}</label>
    <button type="button" :disabled="!canSubmit" @click="close">{{busy ? tx('Закрываем…') : closeLabel}}</button>
   </div>

   <template v-if="manualMatches.length && canLink">
    <h4>{{tx('Строки на проверке: сопоставьте вручную')}}</h4>
    <div v-for="row in manualMatches" :key="`match-${row.line_id}`" class="manual-row">
     <p><b>{{formatShortDate(row.date)}} · {{row.account_name}} · {{money(row.amount, row.currency)}}</b> — {{row.counterparty}} ({{row.counterparty_inn || '—'}}) · {{row.document_number}}<small>{{row.purpose}}</small></p>
     <p class="sub">{{tx(row.reason)}}</p>
     <fieldset :disabled="busy || uncertain"><legend>{{tx('Заявка')}}</legend>
      <label v-for="item in row.candidates" :key="item.request_id" class="check"><input type="radio" :name="`match-${row.line_id}`" :checked="matchPicks[row.line_id] === item.request_id" @change="choose(row, item.request_id)"> {{item.number}} · {{item.counterparty}} · {{tx('до {date}', {date: formatShortDate(item.due_date)})}}</label>
     </fieldset>
     <label>{{tx('Основание (не менее 10 символов)')}}<input :value="matchNotes[row.line_id] || ''" maxlength="1000" :disabled="busy || uncertain" @input="write(row, $event.target.value)"></label>
     <button type="button" class="secondary" :disabled="busy || uncertain || !Number.isInteger(matchPicks[row.line_id]) || (matchNotes[row.line_id] || '').trim().length < 10" @click="match(row)">{{tx('Сопоставить')}}</button>
    </div>
   </template>

   <template v-if="stuckMove.length">
    <h4>{{tx('Ждут переноса операций: {count}', {count: stuckMove.length})}}</h4>
    <p class="sub">{{tx('Списание по этим заявкам учтено выпиской другого банка компании. Такая заявка закроется после «Перенести операции на другой банк»: операции старого банка переносятся на банк заявки, затем проверьте выписки заново.')}}</p>
    <ul class="stuck"><li v-for="item in stuckMove" :key="item.request_id">
     <b>{{item.number}}</b> · {{item.counterparty}} · {{money(item.amount, item.currency)}} · {{formatShortDate(item.date)}} — {{stuckHint(item)}}
     <button v-if="item.action === 'move_operations' && canMove" type="button" class="secondary tiny" :disabled="busy" @click="openMove(item)">{{tx('Открыть перенос операций')}}</button>
    </li></ul>
   </template>
   <template v-if="stuckBeforeCutoff.length">
    <h4>{{tx('Не закрываются переносом операций: {count}', {count: stuckBeforeCutoff.length})}}</h4>
    <ul class="stuck"><li v-for="item in stuckBeforeCutoff" :key="item.request_id">
     <b>{{item.number}}</b> · {{item.counterparty}} · {{money(item.amount, item.currency)}} · {{formatShortDate(item.date)}} — {{stuckHint(item)}}
    </li></ul>
   </template>

   <details v-if="preview.blocked.length" class="review-list"><summary>{{tx('Не закрываются автоматически: {count}', {count: preview.counts?.blocked ?? preview.blocked.length})}}</summary>
    <ul><li v-for="row in preview.blocked" :key="`${row.kind}-${row.line_id}-${row.request_id}`">{{formatShortDate(row.date)}} · {{row.account_name}} · {{money(row.amount, row.currency)}}<template v-if="row.number"> · {{row.number}}</template> — {{tx(row.reason)}}</li></ul>
   </details>
   <details v-if="preview.skipped.length" class="review-list"><summary>{{tx('Выписки не проверены: {count}', {count: preview.skipped.length})}}</summary>
    <ul><li v-for="item in preview.skipped" :key="item.batch_id">{{item.account_name}} · {{formatShortDate(item.period_from)}} – {{formatShortDate(item.period_to)}} · {{item.filename}} — {{tx(item.reason)}}</li></ul>
   </details>

   <template v-if="preview.linked.length">
    <h4>{{tx('Уже привязаны')}}</h4>
    <div class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Счёт')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Сумма')}}</th><th>{{tx('Заявка')}}</th><th></th></tr></thead><tbody>
     <tr v-for="row in preview.linked" :key="row.line_id">
      <td>{{formatShortDate(row.date)}}</td><td>{{row.account_name}}</td>
      <td>{{row.counterparty}}<small>{{row.counterparty_inn || '—'}} · {{row.document_number}}</small></td>
      <td>{{money(row.amount, row.currency)}}</td>
      <td>{{row.number}} · {{row.request_counterparty}}<small v-if="row.manual">{{tx('выбрано вручную')}}</small><small v-if="row.before_category_name">{{tx('Статья до привязки')}}: {{row.before_category_name}}</small></td>
      <td><button v-if="canUnlink && row.can_unlink" type="button" class="secondary tiny" :disabled="busy || uncertain" @click="startUnlink(row)">{{tx('Отвязать от заявки')}}</button></td>
     </tr>
    </tbody></table></div>
    <div v-if="unlinkRow" class="review-actions">
     <p><b>{{tx('Отвязать списание от заявки {number}', {number: unlinkRow.number})}}</b></p>
     <p class="sub">{{tx('Заявка снова станет утверждённой. Списание вернётся в прежнюю статью. Операция банка сохранится.')}}</p>
     <label>{{tx('Причина отвязки (не менее 10 символов)')}}<input v-model="unlinkReason" maxlength="1000" :disabled="busy || uncertain"></label>
     <label class="check"><input v-model="unlinkConfirmed" type="checkbox" :disabled="busy || uncertain"> {{tx('Подтверждаю отвязку списания от заявки.')}}</label>
     <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="unlinkRow = null">{{tx('Отмена')}}</button><button type="button" class="danger" :disabled="busy || uncertain || !unlinkConfirmed || unlinkReason.trim().length < 10" @click="unlink">{{tx('Отвязать')}}</button></div>
    </div>
   </template>
  </template>
 </section>
</template>

<style scoped>
.paid-requests{display:grid;gap:12px;margin:14px 0;min-width:0;padding:16px 18px}
.paid-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.paid-heading button{min-height:40px;min-width:min(100%,222px);justify-content:center}
.paid-requests.inline-search{display:contents}
.inline-search>:not(.paid-heading){grid-column:1/-1;min-width:0}
.inline-search .paid-heading{min-width:0}
.inline-search .paid-heading button{width:100%;min-width:0;height:100%}
@media(max-width:640px){.paid-requests{padding:14px}.paid-heading button{width:100%}}
.paid-requests h3,.paid-requests h4,.paid-requests p{margin:0}
.paid-requests td{white-space:normal;overflow-wrap:anywhere;max-width:340px}.paid-requests small{display:block}
.paid-requests .review-actions{display:grid;gap:7px;max-width:640px}.paid-requests label{display:grid;gap:3px}
.paid-requests label.check{display:flex;gap:8px;align-items:center}
.paid-requests fieldset{border:0;padding:0;margin:0;display:grid;gap:4px}
.paid-requests .manual-row{display:grid;gap:6px;padding:8px 0;border-top:1px solid var(--line, #ddd)}
.paid-requests .failed,.paid-requests .stuck{margin:0;padding-left:18px}
.paid-requests button{max-width:100%;white-space:normal}
</style>
