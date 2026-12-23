<script setup>
// Карточка заявки: маршрут, бюджет статьи, документы с версиями, решения из r.actions и история.
import {ref, computed, onMounted, onUnmounted, nextTick} from 'vue';
import {PRIORITIES, CHANNELS, DEPARTMENTS, DOC_KINDS, requiredDocs, SINGLE_DOCS, DOC_ACCEPT, COMMENT_REQUIRED, stageLabel, steps, decisionOptions,
        missingDocs, budgetRows, budgetNote, periodLabel, minDue, historyLabel, historyNote, historyFile, fileProblem, financeAuthorRoute} from './workflow.js';
import {RETRY_REASON} from './saveFlow.js';
import {tx, N_, formatDate, lang} from '../i18n/index.js';
import CashFundingPanel from './CashFundingPanel.vue';
import CashFundingBatchPanel from './CashFundingBatchPanel.vue';
import TreasuryPanel from './TreasuryPanel.vue';
import PaymentAccountDialog from './PaymentAccountDialog.vue';
import RequestBankMatches from './RequestBankMatches.vue';
import {treasuryKind} from './treasury.js';
import {fundsWarning} from './paymentAccount.js';

const props = defineProps({
  api: {type: Function, required: true},
  id: {type: Number, required: true},
  companyUrl: {type: Function, required: true},
  money: {type: Function, required: true},
  dues: {type: Object, default: () => ({})},
  accounts: {type: Array, default: () => []},
  categories: {type: Array, default: () => []},
});
const emit = defineEmits(['close', 'changed', 'edit', 'record-payment', 'payments-recorded', 'open-request', 'loaded']);

const r = ref(null), error = ref(''), busy = ref(false), notice = ref(''), dialog = ref(null), rules = ref(props.dues);
const decision = ref({action: '', note: '', date: ''}), showHistory = ref({}), removing = ref(null), removeReason = ref('');
const changingBank = ref(false);
const MK = {done: '✓', now: '●', bad: '✕', skip: '–', '': ''};
const PILL = {pending: 'warn', approved: 'good', paid: 'fact', returned: 'warn', cancelled: 'gray', draft: 'gray', rejected: 'bad'};

const can = a => !(a === 'pay' && r.value?.cash_funding?.mode === 'batch') && (r.value?.actions || []).includes(a);
const options = computed(() => r.value ? decisionOptions(r.value) : []);
const financeAuthor = computed(() => financeAuthorRoute(r.value));
const needsComment = computed(() => COMMENT_REQUIRED.includes(decision.value.action));
const byKind = computed(() => {
  const all = r.value?.documents_list || [];
  return Object.fromEntries(Object.keys(DOC_KINDS).map(k => [k, {
    current: all.filter(d => d.kind === k && d.current),
    history: all.filter(d => d.kind === k && !d.current).sort((a, b) => b.version - a.version || b.id - a.id),
  }]));
});
const missing = computed(() => r.value ? missingDocs(r.value) : []);
const required = computed(() => r.value?.required_documents || requiredDocs(r.value?.channel || r.value?.account_kind));
// До отправки файл убирается сразу; после отправки — только прочий документ и с причиной
// (обязательный заменяется новой версией).
const draftLike = computed(() => ['draft', 'returned'].includes(r.value?.status));
// Оплаченная картой заявка до сверки принимает только прочие (закрывающие) документы.
const closingOnly = computed(() => r.value?.status === 'paid');
// После оплаты картой закрывающие документы только добавляются, ничего не убирается.
const canRemove = kind => can('documents') && !closingOnly.value && (draftLike.value || !required.value.includes(kind));
const canUpload = kind => can('documents') && (!closingOnly.value || kind === 'other');

async function load(afterAction = false) {
  try {
    const shownDate = r.value?.date;
    r.value = await props.api(`/api/requests/${props.id}`);
    emit('loaded', r.value);
    if (!options.value.some(o => o[0] === decision.value.action)) decision.value = {action: options.value[0]?.[0] || '', note: '', date: r.value.date};
    // 2.43.0: дата, которую сотрудник не менял, следует за заявкой (иначе повтор после обновления вернул бы прежнюю дату).
    else if (decision.value.date === shownDate || !decision.value.date) decision.value.date = r.value.date;
  } catch (e) {
    // Действие закрыло заявку для этого сотрудника (например, плательщик вернул её финансовому директору):
    // карточка закрывается, список обновляется, прежние кнопки не остаются.
    if (afterAction && e.status === 404) { emit('changed'); emit('close'); return; }
    error.value = e.message;
  }
}

// После успешного действия карточка закрывается; при конфликте версий — тоже, с сообщением сервера.
// fn может вернуть строку — уточнённое сообщение вместо общего.
async function run(fn, message) {
  busy.value = true; error.value = ''; notice.value = '';
  try {
    const extra = await fn();
    notice.value = typeof extra === 'string' && extra ? extra : message; emit('changed'); emit('close'); return true;
  } catch (e) {
    error.value = tx(e.message) + ([409, 428].includes(e.status) ? ' ' + tx('Карточка обновлена.') : '');
    if ([409, 428].includes(e.status)) { await load(true); emit('changed'); }
    return false;
  } finally { busy.value = false; }
}

const json = body => ({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});

async function deleteRequest() {
  const reason = window.prompt(tx('Причина удаления заявки (не менее 10 символов). Платёж останется в операциях.'));
  if (!reason) return;
  if (!window.confirm(tx('Удалить заявку {number} из списка? Проведённые платежи сохранятся.', {number: r.value.number}))) return;
  busy.value = true; error.value = '';
  try {
    await props.api(`/api/requests/${r.value.id}/delete`, json({version:r.value.version, reason}));
    emit('changed'); emit('close');
  } catch (e) { error.value = tx(e.message); if (e.status === 409) await load(); }
  finally { busy.value = false; }
}

function submit() {
  return run(() => props.api(`/api/requests/${r.value.id}/decision`, json({action: 'submit', version: r.value.version})), N_('Заявка отправлена на согласование.'));
}

async function fundingChanged(row, result) {
  if (result?.saved && row?.id === r.value?.id) {
    r.value = row; emit('changed'); emit('close'); return;
  }
  if (row?.id === r.value?.id) r.value = row;
  // A commit returns the authoritative workflow view, while GET includes
  // document versions, people and history. Never treat the short reply as an
  // empty set of attachments after a successful money fact.
  await load(true);
  emit('changed');
}

// Оплата картой и конвертация под валютную заявку возвращают свой ответ; карточку и список читаем заново.
async function treasuryChanged() {
  await load(true);
  emit('changed');
}

// 2.40.0: банк оплаты сменён — карточка остаётся открытой с новым счётом и предупреждением о деньгах.
async function bankChanged(result) {
  changingBank.value = false; error.value = '';
  const linkIds = result?.link_ledger_ids || [];
  notice.value = [tx('Банк оплаты изменён: «{account}».', {account: result?.account?.name || ''}),
    linkIds.length ? tx('Списание уже учтено выпиской нового банка (операция № {ids}): после переноса привяжите его к заявке в «Операции» → выписка → «Заявки, уже оплаченные банком».', {ids: linkIds.join(', ')}) : '',
    fundsWarning(result?.funds, r.value?.currency, props.money)].filter(Boolean).join(' ');
  await load(true);
  emit('changed');
}

async function bankStale(message) {
  changingBank.value = false; notice.value = '';
  error.value = tx(message) + ' ' + tx('Карточка обновлена.');
  await load(true);
  emit('changed');
}

async function batchPaymentsRecorded(result) {
  // Clear every child's stale payment action before any network refresh.
  emit('payments-recorded', result.paid_request_ids);
  error.value = '';
  emit('close');
}

async function decide() {
  if (busy.value) return;
  const {action, note, date} = decision.value;
  if (action === 'close') {
    error.value = ''; notice.value = '';
    if (note.trim().length < 10) { error.value = N_('Укажите причину закрытия не короче 10 символов.'); return; }
    if (!window.confirm(tx('Безвозвратно удалить заявку {number} без оплаты? Будут удалены сама заявка, все её файлы и история. Восстановить их будет невозможно.', {number: r.value.number}))) return;
    busy.value = true;
    try {
      const result = await props.api(`/api/requests/${r.value.id}/decision`, json({action, note, date: null, version: r.value.version}));
      if (result?.deleted !== true || result?.permanent !== true || result.id !== r.value.id) {
        error.value = N_('Сервер не подтвердил удаление заявки. Обновите список перед повторным действием.'); return;
      }
      // The request and its history no longer exist: there is no card to reload.
      emit('changed'); emit('close');
    } catch (e) {
      error.value = tx(e.message) + ([409, 428].includes(e.status) ? ' ' + tx('Карточка обновлена.') : '');
      if ([409, 428].includes(e.status)) await load();
    } finally { busy.value = false; }
    return;
  }
  const ok = await run(() => props.api(`/api/requests/${r.value.id}/decision`, json({action, note, date: action === 'reschedule' || (action === 'approve' && date && date !== r.value.date) ? date : null, version: r.value.version})),
    action === 'return' ? N_('Заявка возвращена на доработку.') : N_('Решение сохранено.'));
  if (ok) { decision.value = {action: options.value[0]?.[0] || '', note: '', date: r.value?.date || ''}; }
}

function upload(kind, event) {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file) return;
  const problem = fileProblem(file);
  if (problem) { error.value = problem; notice.value = ''; return; }
  const replaces = SINGLE_DOCS.includes(kind) && byKind.value[kind].current.length > 0;
  run(async () => {
    // Версия заявки обязательна после отправки: сервер отклонит загрузку по устаревшей карточке.
    const res = await props.api(`/api/requests/${r.value.id}/documents?kind=${kind}`, {method: 'POST', body: file,
      headers: {'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name), 'X-Request-Version': String(r.value.version)}});
    return res.approval_reset ? N_('Документ изменён после отправки: проверка и согласования начаты заново.') : '';
  }, replaces ? N_('Загружена новая версия документа; прежняя осталась в истории.') : N_('Документ приложен.'));
}

function remove(doc) {
  if (draftLike.value) {
    run(() => props.api(`/api/request-documents/${doc.id}`, {method: 'DELETE', headers: {'X-Request-Version': String(r.value.version)}}), N_('Документ убран.'));
    return;
  }
  run(async () => {
    const res = await props.api(`/api/request-documents/${doc.id}/remove`, json({version: r.value.version, reason: removeReason.value}));
    return res.approval_reset ? N_('Документ убран: проверка и согласования начаты заново.') : '';
  }, N_('Документ убран.')).then(ok => { if (ok) { removing.value = null; removeReason.value = ''; } });
}

const when = s => s ? formatDate(new Date(s.replace(' ', 'T') + (/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? '' : 'Z')), {timeZone: 'Asia/Tashkent', day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
const dateRu = d => d ? d.split('-').reverse().join('.') : '';
// 2.43.0: сегодняшняя дата в часовом поясе браузера — только подсказка полю; дату проверяет сервер.
const today = (() => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; })();
// Комментарии в истории — текст сотрудников; переводится только автоматическая причина формы.
const noteText = detail => { const note = historyNote(detail); return note === RETRY_REASON ? tx(note) : note; };

function close() { if (!busy.value) emit('close'); }
function onKey(e) {
  if (e.key === 'Escape') { close(); return; }
  if (e.key !== 'Tab' || !dialog.value) return;
  const controls = [...dialog.value.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href]')]
    .filter(n => n.getClientRects().length);
  const first = controls[0], last = controls.at(-1);
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
}
onMounted(async () => {
  document.addEventListener('keydown', onKey); await load(); await nextTick(); dialog.value?.querySelector('button')?.focus();
  if (can('reschedule')) {
    try { rules.value = (await props.api('/api/request-rules')).due_minimums; } catch { /* сервер проверит дату переноса */ }
  }
});
onUnmounted(() => document.removeEventListener('keydown', onKey));
</script>

<template>
  <div class="modal-backdrop">
    <section ref="dialog" class="modal rq-sheet" role="dialog" aria-modal="true" aria-labelledby="rq-card-title">
      <div class="section-head"><h2 id="rq-card-title">{{ r ? r.number + ' · ' + r.counterparty : tx('Заявка') }}</h2>
        <button type="button" class="ghost icon-btn" :aria-label="tx('Закрыть')" :disabled="busy" @click="close">✕</button></div>
      <p v-if="!r && !error" class="sub" role="status">{{ tx('Загрузка заявки…') }}</p>
      <template v-if="r">
        <div class="rq-head">
          <span class="pill" :class="PILL[r.status]">{{ stageLabel(r) }}</span>
          <span v-if="r.overdue" class="pill bad">{{ tx('Срок оплаты прошёл') }}</span>
          <b class="num rq-amount">{{ money(r.status==='paid' && r.installment?.original || r.amount) }} <small>{{ r.currency }}</small></b>
        </div>
        <p v-if="r.installment?.original" class="num">
          {{tx('Оплачено {paid} из {total}',{paid:money(r.installment.paid),total:money(r.installment.original)})}} {{r.currency}}
          <b v-if="r.status==='approved'"> · {{tx('Осталось оплатить')}} {{money(r.installment.remaining)}} {{r.currency}}</b>
        </p>
        <div class="trk" :aria-label="tx('Этапы заявки')"><template v-for="(s, i) in steps(r)" :key="i"><span v-if="i" class="ln"></span>
          <span class="st" :class="s.c === 'skip' ? 'skip' : s.c"><u>{{ MK[s.c] }}</u>{{ s.l }}</span></template></div>
        <p class="sub rq-route">{{ financeAuthor ? tx('Маршрут: проверка бухгалтера → директор → оплата.') : tx('Маршрут: проверка бухгалтера → финансовый директор → директор по политике статьи → оплата.') }} {{ tx(r.route?.reason) }}</p>

        <dl class="kv rq-kv">
          <template v-if="r.counterparty_inn"><dt>{{ tx('ИНН контрагента') }}</dt><dd>{{ r.counterparty_inn }}</dd></template>
          <template v-if="r.department"><dt>{{ tx('Отдел') }}</dt><dd>{{lang==='uz'&&r.department_name_uz?r.department_name_uz:(r.department_label||tx(DEPARTMENTS[r.department]||r.department))}}</dd></template>
          <dt>{{ tx('Статья') }}</dt><dd>{{ r.category }}</dd>
          <dt>{{ tx('Канал и счёт') }}</dt><dd>{{ tx(CHANNELS[r.channel] || r.channel) }} · {{ r.account }}<span v-if="r.account_hidden" class="pill warn rq-old-bank">{{ tx('Старый банк (карточка скрыта)') }}</span></dd>
          <dt>{{ tx('Плановая дата') }}</dt><dd>{{ dateRu(r.date) }} · {{ tx('{priority} приоритет', {priority: tx(PRIORITIES[r.priority])}) }}</dd>
          <dt>{{ tx('Назначение платежа') }}</dt><dd>{{ r.purpose }}</dd>
          <template v-if="r.project"><dt>{{ tx('Проект') }}</dt><dd>{{ r.project }}</dd></template>
          <dt>{{ tx('Автор') }}</dt><dd>{{ r.people?.creator_id }}</dd>
          <template v-if="r.people?.last_editor_id && r.last_editor_id !== r.creator_id"><dt>{{ tx('Последний редактор') }}</dt><dd>{{ r.people.last_editor_id }}</dd></template>
          <template v-if="r.people?.checked_by"><dt>{{ tx('Проверил') }}</dt><dd>{{ r.people.checked_by }}</dd></template>
          <template v-if="r.people?.finance_approved_by"><dt>{{ tx('Фин. директор') }}</dt><dd>{{ r.people.finance_approved_by }}</dd></template>
          <template v-else-if="financeAuthor"><dt>{{ tx('Фин. директор') }}</dt><dd>{{ tx('Автор заявки · не согласует') }}</dd></template>
          <template v-if="r.people?.approved_by && r.approved_by !== r.finance_approved_by"><dt>{{ tx('Директор') }}</dt><dd>{{ r.people.approved_by }}</dd></template>
          <template v-if="r.decision_note"><dt>{{ tx('Комментарий') }}</dt><dd>{{ r.decision_note }}</dd></template>
        </dl>

        <CashFundingPanel v-if="r.cash_funding" :api="api" :request="r" :money="money" :accounts="accounts" @busy="busy = $event" @changed="fundingChanged" />
        <CashFundingBatchPanel v-if="r.cash_funding?.mode === 'batch' && r.cash_funding.state === 'received'" :api="api" :request="r" :money="money" @busy="busy = $event" @paid="batchPaymentsRecorded" />
        <TreasuryPanel v-if="treasuryKind(r)" :api="api" :request="r" :money="money" @busy="busy = $event" @changed="treasuryChanged" :accounts="accounts" :categories="categories" @open-request="emit('open-request', $event)" />

        <section v-if="r.budget_card && r.cash_funding?.mode !== 'batch'" class="budget-check" :class="r.budget_card.status" :aria-label="tx('Бюджет статьи')">
          <strong>{{ tx('Бюджет статьи «{category}» · {period}', {category: r.category, period: periodLabel(r.budget_card.period)}) }}</strong>
          <dl v-if="r.budget_card.budget_set" class="budget-grid">
            <template v-for="[label, value] in budgetRows(r.budget_card)" :key="label"><dt>{{ label }}</dt><dd><b>{{ money(value) }}</b> {{ r.currency }}</dd></template>
          </dl>
          <p v-if="budgetNote(r.budget_card)" class="sub">{{ budgetNote(r.budget_card) }}</p>
        </section>

        <h3 class="rq-sec">{{ tx('Документы') }}</h3>
        <p v-if="missing.length && draftLike" class="warning">{{ tx('Для отправки не хватает: {list}.', {list: missing.map(k => tx(DOC_KINDS[k])).join(', ')}) }}</p>
        <div class="rq-docs">
          <section v-for="(label, kind) in DOC_KINDS" :key="kind" class="rq-doc">
            <div class="rq-doc-h"><b>{{ tx(label) }}</b><span class="pill" :class="required.includes(kind) ? (byKind[kind].current.length ? 'good' : 'warn') : 'gray'">{{ required.includes(kind) ? tx('Обязательно') : tx('Необязательно') }}</span></div>
            <ul v-if="byKind[kind].current.length" class="rq-files">
              <li v-for="d in byKind[kind].current" :key="d.id">
                <a :href="companyUrl(d.url)">{{ d.filename }}</a><small>{{ tx('версия {n}', {n: d.version}) }} · {{ d.created_by }} · {{ when(d.created_at) }}</small>
                <span v-if="canRemove(kind)" class="actions">
                  <button type="button" class="ghost tiny" :disabled="busy" @click="draftLike ? remove(d) : (removing = d.id)">{{ tx('Убрать') }}</button>
                </span>
                <form v-if="removing === d.id && !draftLike" class="rq-inline" @submit.prevent="remove(d)"><input v-model="removeReason" minlength="10" maxlength="1000" required :placeholder="tx('Причина, не короче 10 символов')" :aria-label="tx('Причина')">
                  <button class="tiny" :disabled="busy">{{ tx('Убрать') }}</button><button type="button" class="ghost tiny" @click="removing = null">{{ tx('Назад') }}</button></form>
              </li>
            </ul>
            <p v-else class="sub">{{ tx('Файл не приложен.') }}</p>
            <label v-if="canUpload(kind)" class="button secondary tiny file-btn">{{ SINGLE_DOCS.includes(kind) && byKind[kind].current.length ? tx('Заменить файл') : tx('Приложить файл') }}<input type="file" :accept="DOC_ACCEPT" :disabled="busy" @change="upload(kind, $event)"></label>
            <button v-if="byKind[kind].history.length" type="button" class="ghost tiny" :aria-expanded="!!showHistory[kind]" @click="showHistory[kind] = !showHistory[kind]">{{ showHistory[kind] ? tx('Скрыть прежние версии') : tx('Прежние версии: {n}', {n: byKind[kind].history.length}) }}</button>
            <ul v-if="showHistory[kind]" class="rq-files old">
              <li v-for="d in byKind[kind].history" :key="d.id"><a :href="companyUrl(d.url)">{{ d.filename }}</a><small>{{ tx('версия {n}', {n: d.version}) }} · {{ SINGLE_DOCS.includes(kind) ? tx('заменена или убрана') : tx('убран') }} · {{ d.created_by }} · {{ when(d.created_at) }}</small></li>
            </ul>
          </section>
        </div>
        <p class="sub">{{ tx('PDF, PNG, JPEG, DOCX или XLSX до 10 МБ. После отправки новая версия документа или удаление прочего документа начинают проверку и согласования заново.') }}</p>

        <div class="form-actions rq-actions">
          <button v-if="can('delete')" type="button" class="secondary" :disabled="busy" @click="deleteRequest">{{ tx('Удалить заявку') }}</button>
          <button v-if="can('edit')" type="button" class="secondary" :disabled="busy" @click="emit('edit', r)">{{ tx('Изменить') }}</button>
          <button v-if="can('submit')" type="button" :disabled="busy || missing.length > 0" @click="submit">{{ tx('Отправить на согласование') }}</button>
          <button v-if="can('pay')" type="button" :disabled="busy" @click="emit('record-payment', r)">{{ tx('Факт оплаты') }}</button>
          <button v-else-if="can('pay_wait') && r.pay_wait" type="button" disabled :title="tx('Дату оплаты назначил согласующий. Перенести её может финансовый директор или директор.')">{{ tx('Можно оплатить с {date}', {date: dateRu(r.pay_wait)}) }}</button>
          <button v-if="can('change_bank') && !changingBank" type="button" class="secondary" :disabled="busy" @click="changingBank = true; notice = ''">{{ tx('Сменить банк оплаты') }}</button>
        </div>
        <PaymentAccountDialog v-if="changingBank && can('change_bank')" :api="api" :request="r" :accounts="accounts"
          @busy="busy = $event" @done="bankChanged" @cancel="changingBank = false" @stale="bankStale" />
        <RequestBankMatches v-if="(can('pay') || can('pay_wait')) && r.channel === 'bank'" :api="api" :request="r" :money="money" @busy="busy = $event" @changed="treasuryChanged" />

        <p v-if="r.payment_excluded" class="warning" style="margin-top:14px">{{ r.payment_excluded === 'section'
          ? tx('Раздел «Заявки» или «Операции» закрыт для вас либо открыт только для просмотра, поэтому сайт не примет от вас оплату. Доступ меняет администратор.')
          : tx('Оплату этой заявки проводит другой сотрудник: вы создали, изменили или согласовали её. Если банк уже списал деньги, второй раз не платите: верните заявку финансовому директору, после нового согласования она закроется по выписке. Если ещё не списал, администратор назначает второго бухгалтера или ВрИО.') }}</p>
        <p v-if="r.decision_excluded" class="warning" style="margin-top:14px">{{ tx('Вы уже участвовали в этой заявке: создали или изменили её либо согласовали на другом этапе. Решение принимает другой сотрудник. Если его нет, администратор назначает ВрИО из тех, кто в заявке не участвовал.') }}</p>
        <form v-if="options.length" class="rq-decision card" @submit.prevent="decide">
          <h3>{{ tx('Решение') }}</h3>
          <div class="form-grid">
            <label>{{ tx('Действие') }}<select v-model="decision.action" required><option v-for="o in options" :key="o[0]" :value="o[0]">{{ o[1] }}</option></select></label>
            <label v-if="decision.action === 'reschedule'">{{ tx('Новая дата') }}<input v-model="decision.date" type="date" :min="today" required></label>
            <label v-if="decision.action === 'approve'">{{ tx('Дата оплаты (можно перенести)') }}<input v-model="decision.date" type="date" :min="decision.date === r.date ? null : today"></label>
            <label class="wide">{{ needsComment ? tx('Комментарий (обязательно, от 10 символов)') : tx('Комментарий') }}<textarea v-model="decision.note" :minlength="needsComment ? 10 : 0" :required="needsComment" maxlength="2000"></textarea></label>
          </div>
          <p v-if="decision.action === 'approve' && decision.date && decision.date !== r.date" class="sub">{{ tx('Заявка будет утверждена с датой оплаты {date}. «Факт оплаты» у плательщика откроется в эту дату.', {date: dateRu(decision.date)}) }}</p>
          <p v-if="decision.action === 'reschedule'" class="sub">{{ tx('Финансовый директор и директор переносят дату без нового согласования: заявка остаётся в своём статусе, «Факт оплаты» откроется в новую дату. Свою заявку и перенос администратором сайт возвращает на согласование.') }}</p>
          <p v-if="decision.action === 'close'" class="sub">{{ tx('Закрытие без оплаты безвозвратно удалит заявку, все её файлы и историю. Восстановление невозможно. Сначала укажите причину, затем подтвердите удаление.') }}</p>
          <div class="form-actions"><button type="submit" :disabled="busy">{{ busy ? tx('Сохраняем…') : tx('Подтвердить решение') }}</button></div>
        </form>

        <p v-if="notice" class="notice" role="status">{{ tx(notice) }}</p>
        <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>

        <h3 class="rq-sec">{{ tx('История') }}</h3>
        <ol class="rq-history">
          <li v-for="h in r.history" :key="h.id"><time>{{ when(h.at) }}</time><b>{{ historyLabel(h.action) }}</b>
            <span>{{ h.user }}{{ h.role ? ' · ' + tx(h.role) : '' }}{{ h.acting_for ? ' · ' + tx('ВрИО за {name}', {name: h.acting_for}) : '' }}{{ h.ip ? ' · IP ' + h.ip : '' }}</span>
            <small v-if="historyFile(h.detail)">{{ historyFile(h.detail) }}</small>
            <q v-if="historyNote(h.detail)">{{ noteText(h.detail) }}</q></li>
        </ol>
      </template>
      <p v-else-if="error" class="error" role="alert">{{ tx(error) }}</p>
    </section>
  </div>
</template>
